"""GitLab API 客户端（httpx async，面向 13.12 的 API v4）。

只做本系统需要的调用：项目扫描 / webhook 配置 / MR 查询与创建 /
每日提交统计 / pipeline job 日志。token 由调用方解密后传入。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import quote

import httpx

log = logging.getLogger(__name__)

# 13.12 实测：与 Hermes 脚本一致的并发拐点
_CONCURRENCY = 16
_TIMEOUT = httpx.Timeout(30.0, connect=10.0)
# GET 瞬时传输错误重试退避（3 次重试 / 共 4 次请求；除 create_mr 外的写操作不重试）
_GET_RETRY_DELAYS = (1.0, 2.0, 4.0)
# 写操作（建 MR）只在传输层错误/超时/5xx 时退避重试；配合 create_mr 幂等兜底，
# 即使上一次请求已在服务端建成功，重试拿到 409 也会查回已有 MR。
_POST_RETRY_DELAYS = (1.0, 2.0, 4.0)


@dataclass
class GitlabClient:
    base_url: str  # https://git.example.com
    token: str
    # 同一实例内按 username 缓存 user id（含查不到 -> None），避免同一 MR 多人重复查同一个人
    _user_id_cache: dict[str, int | None] = field(default_factory=dict, repr=False, compare=False)

    @property
    def api(self) -> str:
        return f"{self.base_url.rstrip('/')}/api/v4"

    def _headers(self) -> dict[str, str]:
        return {"PRIVATE-TOKEN": self.token}

    async def _get(self, client: httpx.AsyncClient, url: str, **kwargs) -> httpx.Response:
        """GET 读请求：传输层瞬时错误按 _GET_RETRY_DELAYS 退避重试；写操作不走这里。"""
        for delay in _GET_RETRY_DELAYS:
            try:
                return await client.get(url, **kwargs)
            except httpx.TransportError as exc:
                log.warning("gitlab GET %s failed (%s), retry in %ss", url, exc, delay)
                await asyncio.sleep(delay)
        return await client.get(url, **kwargs)

    async def _post(self, client: httpx.AsyncClient, url: str, **kwargs) -> httpx.Response:
        """POST 写请求：传输层/超时/5xx 按 _POST_RETRY_DELAYS 退避重试；4xx 不重试。"""
        for delay in _POST_RETRY_DELAYS:
            try:
                r = await client.post(url, **kwargs)
            except httpx.TransportError as exc:
                log.warning("gitlab POST %s failed (%s), retry in %ss", url, exc, delay)
                await asyncio.sleep(delay)
                continue
            if r.status_code >= 500:
                log.warning(
                    "gitlab POST %s got HTTP %s, retry in %ss", url, r.status_code, delay
                )
                await asyncio.sleep(delay)
                continue
            return r
        try:
            return await client.post(url, **kwargs)
        except httpx.TransportError as exc:
            log.warning("gitlab POST %s failed (%s), giving up", url, exc)
            raise

    async def whoami(self, client: httpx.AsyncClient) -> dict:
        """校验 token 归属：返回 {"id": 42, "username": ..., "name": ..., "email": ...}。"""
        r = await self._get(client, f"{self.api}/user", headers=self._headers())
        r.raise_for_status()
        return r.json()

    async def get_project(self, client: httpx.AsyncClient, ref: int | str) -> dict:
        """按 id 或 group/repo 路径取项目；无权限时 404（个人账号派发前的权限预检）。"""
        r = await self._get(client, f"{self.api}/projects/{ref}", headers=self._headers())
        r.raise_for_status()
        return r.json()

    async def list_admin_projects(self, client: httpx.AsyncClient) -> list[dict]:
        """有 Maintainer(40)+ 权限的项目。"""
        out: list[dict] = []
        page = 1
        while True:
            r = await self._get(client,
                f"{self.api}/projects",
                params={"membership": "true", "min_access_level": 40, "per_page": 100, "page": page},
                headers=self._headers(),
            )
            r.raise_for_status()
            batch = r.json()
            out.extend(batch)
            if len(batch) < 100 or page >= 20:
                return out
            page += 1

    async def list_webhooks(self, client: httpx.AsyncClient, project_id: int) -> list[dict]:
        r = await self._get(client, f"{self.api}/projects/{project_id}/hooks", headers=self._headers())
        r.raise_for_status()
        return r.json()

    async def list_project_members(self, client: httpx.AsyncClient, project_id: int) -> list[dict]:
        """项目成员（members/all 含继承的组权限）。成员对配的 GitLab 一方。

        必须翻页：GitLab 默认每页 20 人，大项目里排在 20 名之后的人会整个漏掉。
        """
        out: list[dict] = []
        page = 1
        while True:
            r = await self._get(client,
                f"{self.api}/projects/{project_id}/members/all",
                params={"per_page": 100, "page": page},
                headers=self._headers(),
            )
            r.raise_for_status()
            batch = r.json()
            out.extend(m for m in batch if m.get("state") == "active")
            if len(batch) < 100 or page >= 20:
                return out
            page += 1

    async def ensure_webhook(
        self,
        client: httpx.AsyncClient,
        project_id: int,
        url: str,
        secret: str,
        events: list[str],
    ) -> bool:
        """幂等：已有同 URL 的 hook 就地更新（token/事件），没有才新建。返回是否新建。

        GitLab 的 hooks 查询接口不回显 token，没法比对旧值；只在「同 URL 已存在」时跳过，
        就会留下「地址对、token 错」的 hook —— 事件全被 403，评审永远不入队。
        所以每次都 PUT 一遍：幂等、代价一次请求，保证 secret 与平台一致。
        """
        body = {
            "url": url,
            "token": secret,
            "push_events": "push" in events,
            "merge_requests_events": "merge_request" in events,
            "pipeline_events": "pipeline" in events,
            "deployment_events": "deployment" in events,
            "job_events": False,
            "enable_ssl_verification": False,  # 私有网络自签场景
        }
        for hook in await self.list_webhooks(client, project_id):
            if hook.get("url") != url:
                continue
            r = await client.put(
                f"{self.api}/projects/{project_id}/hooks/{hook['id']}",
                json=body,
                headers=self._headers(),
            )
            r.raise_for_status()
            return False
        r = await client.post(
            f"{self.api}/projects/{project_id}/hooks",
            json=body,
            headers=self._headers(),
        )
        r.raise_for_status()
        return True

    async def delete_webhook(self, client: httpx.AsyncClient, project_id: int, hook_id: int) -> None:
        r = await client.delete(
            f"{self.api}/projects/{project_id}/hooks/{hook_id}", headers=self._headers()
        )
        r.raise_for_status()

    async def list_merge_requests(self, client: httpx.AsyncClient, project_id: int, **params) -> list[dict]:
        r = await self._get(client,
            f"{self.api}/projects/{project_id}/merge_requests",
            params={"per_page": 100, **params},
            headers=self._headers(),
        )
        r.raise_for_status()
        return r.json()

    async def list_deployments(self, client: httpx.AsyncClient, project_id: int, **params) -> list[dict]:
        """项目部署记录（13.12 可用）：environment{name}/sha/ref/status/created_at。"""
        r = await self._get(client,
            f"{self.api}/projects/{project_id}/deployments",
            params={"per_page": 50, "order_by": "updated_at", "sort": "desc", **params},
            headers=self._headers(),
        )
        r.raise_for_status()
        return r.json()

    async def commit_branches(
        self, client: httpx.AsyncClient, project_id: int, sha: str
    ) -> list[dict]:
        """提交所在分支（13.12 可用）：部署 hook 缺 ref 时的兜底。"""
        r = await self._get(client,
            f"{self.api}/projects/{project_id}/repository/commits/{sha}/refs",
            params={"type": "branch", "per_page": 100},
            headers=self._headers(),
        )
        r.raise_for_status()
        return r.json()

    async def list_environments(self, client: httpx.AsyncClient, project_id: int) -> list[dict]:
        """项目环境列表（供“部署触发测试”的映射下拉）。"""
        r = await self._get(client,
            f"{self.api}/projects/{project_id}/environments",
            params={"per_page": 100},
            headers=self._headers(),
        )
        r.raise_for_status()
        return r.json()

    async def _list_paged(self, client: httpx.AsyncClient, url: str) -> list[dict]:
        """按 per_page=100 翻页（最多 20 页），列表接口共用。"""
        out: list[dict] = []
        page = 1
        while True:
            r = await self._get(client, url, params={"per_page": 100, "page": page}, headers=self._headers())
            r.raise_for_status()
            batch = r.json()
            out.extend(batch)
            if len(batch) < 100 or page >= 20:
                return out
            page += 1

    async def list_branches(self, client: httpx.AsyncClient, project_id: int) -> list[dict]:
        """项目分支列表（系统弹窗的分支下拉）。"""
        return await self._list_paged(
            client, f"{self.api}/projects/{project_id}/repository/branches"
        )

    async def list_tags(self, client: httpx.AsyncClient, project_id: int) -> list[dict]:
        """项目 tag 列表（AI 开发基准分支下拉）。"""
        return await self._list_paged(
            client, f"{self.api}/projects/{project_id}/repository/tags"
        )

    async def branch_exists(
        self, client: httpx.AsyncClient, project_id: int, branch: str
    ) -> bool:
        """项目分支是否存在（MR 目标分支防线；404 = 不存在）。"""
        r = await self._get(
            client,
            f"{self.api}/projects/{project_id}/repository/branches/{quote(branch, safe='')}",
            headers=self._headers(),
        )
        if r.status_code == 404:
            return False
        r.raise_for_status()
        return True

    async def branch_head_sha(
        self, client: httpx.AsyncClient, project_id: int, ref: str
    ) -> str | None:
        """分支或 tag 当前指向的 commit sha（先按分支查、再按 tag 查；都不存在返回 None）。"""
        encoded = quote(ref, safe="")
        for kind in ("branches", "tags"):
            r = await client.get(
                f"{self.api}/projects/{project_id}/repository/{kind}/{encoded}",
                headers=self._headers(),
            )
            if r.status_code == 404:
                continue
            r.raise_for_status()
            data = r.json()
            commit = data.get("commit") or {}
            sha = commit.get("id") or data.get("target")
            return str(sha) if sha else None
        return None

    async def compare_refs(
        self, client: httpx.AsyncClient, project_id: int, from_ref: str, to_ref: str
    ) -> dict:
        """比较 from..to（GitLab compare 接口）：返回 commits / diffs 等。"""
        r = await self._get(
            client,
            f"{self.api}/projects/{project_id}/repository/compare",
            params={"from": from_ref, "to": to_ref},
            headers=self._headers(),
        )
        r.raise_for_status()
        return r.json()

    async def find_open_mr(
        self, client: httpx.AsyncClient, project_id: int, *, source_branch: str
    ) -> dict | None:
        """按 source_branch 查 open MR：创建前幂等复用，以及 POST 409 时兜底查回。"""
        r = await self._get(
            client,
            f"{self.api}/projects/{project_id}/merge_requests",
            params={"state": "opened", "source_branch": source_branch, "per_page": 100},
            headers=self._headers(),
        )
        r.raise_for_status()
        rows = r.json()
        if not isinstance(rows, list):
            return None
        for mr in rows:
            if not isinstance(mr, dict):
                continue
            state = mr.get("state")
            if state and state != "opened":
                continue
            branch = mr.get("source_branch")
            if branch and branch != source_branch:
                continue
            return mr
        return None

    async def create_mr(
        self,
        client: httpx.AsyncClient,
        project_id: int,
        *,
        source: str,
        target: str,
        title: str,
        description: str,
        assignee_usernames: list[str],
        labels: str = "ai-gen",
    ) -> dict:
        # 幂等：同一 source_branch 已有 open MR（上一次成功但回调/派发重试）直接复用
        existing = await self.find_open_mr(client, project_id, source_branch=source)
        if existing:
            log.info("gitlab create_mr reuse existing open MR !%s for %s", existing.get("iid"), source)
            return existing

        # 13.12 CE 只能挂一个 assignee（多值实测只保留第一个），
        # 其余负责人在描述里 @ 到展示；真正的审核人通过 reviewer_ids 写入（才会触发 reviewer 通知）。
        user_ids = await self._user_ids(client, assignee_usernames)
        assignee_id = user_ids[0] if user_ids else None
        mention = " ".join(f"@{u}" for u in assignee_usernames)
        payload: dict = {
            "source_branch": source,
            "target_branch": target,
            "title": title,
            "description": f"{description}\n\n审核人：{mention}" if mention else description,
            "assignee_id": assignee_id,
            "labels": labels,
            "remove_source_branch": False,
        }
        if user_ids:
            payload["reviewer_ids"] = user_ids
        url = f"{self.api}/projects/{project_id}/merge_requests"
        r = await self._post(client, url, json=payload, headers=self._headers())
        if r.status_code == 409:
            existing = await self.find_open_mr(client, project_id, source_branch=source)
            if existing:
                log.info(
                    "gitlab create_mr 409 -> reuse existing open MR !%s for %s",
                    existing.get("iid"),
                    source,
                )
                return existing
        if user_ids and r.status_code in (400, 422):
            # 极旧版本 / CE 限制不接受 reviewer_ids：降级重试，绝不让 MR 创建失败
            log.warning(
                "gitlab create_mr rejected reviewer_ids=%s (HTTP %s: %s), retrying without it",
                user_ids, r.status_code, r.text[:300],
            )
            payload.pop("reviewer_ids", None)
            r = await self._post(client, url, json=payload, headers=self._headers())
            if r.status_code == 409:
                existing = await self.find_open_mr(client, project_id, source_branch=source)
                if existing:
                    log.info(
                        "gitlab create_mr 409 -> reuse existing open MR !%s for %s",
                        existing.get("iid"),
                        source,
                    )
                    return existing
        r.raise_for_status()
        return r.json()

    async def update_mr(
        self,
        client: httpx.AsyncClient,
        project_id: int,
        mr_iid: int,
        *,
        title: str | None = None,
        labels: str | None = None,
        target_branch: str | None = None,
        description: str | None = None,
    ) -> dict:
        """更新已有 MR 的标题/标签/目标分支（微调期间设 Draft、打 vega-fine-tune 标签）。"""
        payload: dict = {}
        if title is not None:
            payload["title"] = title
        if labels is not None:
            payload["labels"] = labels
        if target_branch is not None:
            payload["target_branch"] = target_branch
        if description is not None:
            payload["description"] = description
        if not payload:
            r = await self._get(
                client,
                f"{self.api}/projects/{project_id}/merge_requests/{mr_iid}",
                headers=self._headers(),
            )
            r.raise_for_status()
            return r.json()
        r = await client.put(
            f"{self.api}/projects/{project_id}/merge_requests/{mr_iid}",
            json=payload,
            headers=self._headers(),
        )
        r.raise_for_status()
        return r.json()

    async def _user_id(self, client: httpx.AsyncClient, username: str) -> int | None:
        if username in self._user_id_cache:
            return self._user_id_cache[username]
        r = await self._get(client, f"{self.api}/users", params={"username": username}, headers=self._headers())
        r.raise_for_status()
        users = r.json()
        uid = users[0].get("id") if users else None
        self._user_id_cache[username] = uid
        return uid

    async def _user_ids(self, client: httpx.AsyncClient, usernames: list[str]) -> list[int]:
        """把用户名列表解析为去重后的 user id 列表；解析不到的记 warning 并跳过。"""
        out: list[int] = []
        seen_names: set[str] = set()
        for u in usernames:
            if not u or u in seen_names:
                continue
            seen_names.add(u)
            uid = await self._user_id(client, u)
            if uid is None:
                log.warning("gitlab user not found for username %r, skipped from reviewers/assignee", u)
                continue
            if uid not in out:
                out.append(uid)
        return out

    async def project_commits(
        self, client: httpx.AsyncClient, project_id: int, *, since: datetime, until: datetime
    ) -> list[dict]:
        """with_stats 拿增删行；13.12 该接口单页上限 100、只翻 5 页（日报足够）。"""
        out: list[dict] = []
        for page in range(1, 6):
            r = await self._get(client,
                f"{self.api}/projects/{project_id}/repository/commits",
                params={
                    "since": since.isoformat(),
                    "until": until.isoformat(),
                    "with_stats": "true",
                    "per_page": 100,
                    "page": page,
                },
                headers=self._headers(),
            )
            r.raise_for_status()
            batch = r.json()
            out.extend(batch)
            if len(batch) < 100:
                return out
        return out

    async def commit_diff(self, client: httpx.AsyncClient, project_id: int, sha: str) -> list[dict]:
        """单个提交改动的文件列表（热点文件统计用）；大提交翻页，5 页封顶。"""
        out: list[dict] = []
        for page in range(1, 6):
            r = await self._get(client,
                f"{self.api}/projects/{project_id}/repository/commits/{sha}/diff",
                params={"per_page": 100, "page": page},
                headers=self._headers(),
            )
            r.raise_for_status()
            batch = r.json()
            out.extend(batch)
            if len(batch) < 100:
                return out
        return out

    async def pipeline_jobs(self, client: httpx.AsyncClient, project_id: int, pipeline_id: int) -> list[dict]:
        r = await self._get(client,
            f"{self.api}/projects/{project_id}/pipelines/{pipeline_id}/jobs",
            headers=self._headers(),
        )
        r.raise_for_status()
        return r.json()

    async def pipeline_bridges(self, client: httpx.AsyncClient, project_id: int, pipeline_id: int) -> list[dict]:
        """pipeline 的 bridge（trigger）jobs：父流水线失败常发生在下游触发环节。"""
        r = await self._get(client,
            f"{self.api}/projects/{project_id}/pipelines/{pipeline_id}/bridges",
            headers=self._headers(),
        )
        r.raise_for_status()
        return r.json()

    async def job_trace(self, client: httpx.AsyncClient, project_id: int, job_id: int) -> str:
        r = await self._get(client,
            f"{self.api}/projects/{project_id}/jobs/{job_id}/trace", headers=self._headers()
        )
        r.raise_for_status()
        return r.text

    async def mr_detail(self, client: httpx.AsyncClient, project_id: int, mr_iid: int) -> dict:
        r = await self._get(client,
            f"{self.api}/projects/{project_id}/merge_requests/{mr_iid}", headers=self._headers()
        )
        r.raise_for_status()
        return r.json()

    async def mr_changes(self, client: httpx.AsyncClient, project_id: int, mr_iid: int) -> list[dict]:
        """MR 改动文件列表（13.12 changes 接口）。"""
        r = await self._get(client,
            f"{self.api}/projects/{project_id}/merge_requests/{mr_iid}/changes", headers=self._headers()
        )
        r.raise_for_status()
        return r.json().get("changes") or []

    async def mr_pipelines(self, client: httpx.AsyncClient, project_id: int, mr_iid: int) -> list[dict]:
        """MR 关联 pipeline（13.12），按 sha 前缀匹配取本提交的。"""
        r = await self._get(client,
            f"{self.api}/projects/{project_id}/merge_requests/{mr_iid}/pipelines", headers=self._headers()
        )
        r.raise_for_status()
        return r.json()

    async def close_mr(self, client: httpx.AsyncClient, project_id: int, mr_iid: int) -> dict:
        """关闭 MR（state_event=close）：返工新 MR 建好后取代旧 open MR。"""
        r = await client.put(
            f"{self.api}/projects/{project_id}/merge_requests/{mr_iid}",
            json={"state_event": "close"},
            headers=self._headers(),
        )
        r.raise_for_status()
        return r.json()

    async def add_mr_note(self, client: httpx.AsyncClient, project_id: int, mr_iid: int, body: str) -> dict:
        r = await client.post(
            f"{self.api}/projects/{project_id}/merge_requests/{mr_iid}/notes",
            json={"body": body},
            headers=self._headers(),
        )
        r.raise_for_status()
        return r.json()

    async def approve_mr(self, client: httpx.AsyncClient, project_id: int, mr_iid: int) -> bool:
        """409/405（已批/未开 approvals/不能自批）一律容忍为 False，不 raise。"""
        r = await client.post(
            f"{self.api}/projects/{project_id}/merge_requests/{mr_iid}/approve", headers=self._headers()
        )
        return r.status_code in (200, 201)

    async def merge_mr(self, client: httpx.AsyncClient, project_id: int, mr_iid: int, sha: str) -> dict:
        """带 sha 合并：期间有新推送 GitLab 直接 406 拒绝（防竞态）。失败 raise。"""
        r = await client.put(
            f"{self.api}/projects/{project_id}/merge_requests/{mr_iid}/merge",
            json={"sha": sha, "should_remove_source_branch": False},
            headers=self._headers(),
        )
        r.raise_for_status()
        return r.json()


async def gather_concurrently(coro_factories: list, limit: int = _CONCURRENCY) -> list:
    sem = asyncio.Semaphore(limit)

    async def wrapped(f):
        async with sem:
            try:
                return await f()
            except Exception:  # noqa: BLE001 单项目失败不拖垮整轮统计
                return None

    return await asyncio.gather(*(wrapped(f) for f in coro_factories))


def client_ctx():
    return httpx.AsyncClient(timeout=_TIMEOUT, verify=False)  # 私有网络自签；13.12 环境已知如此
