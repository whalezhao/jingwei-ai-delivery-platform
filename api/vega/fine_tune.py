"""人工微调 AI 结果（Fine-tune）核心业务：分支/MR 规则、回合派发、预览与签名 token。

方案 v3（item 337）P0+P1 的后端共享逻辑；路由层在 routers/fine_tune.py，
runner 结果收尾在 routers/runner_api.py，Preview Gateway 在 preview_gateway.py。

关键约束：
- 不新建 DevTask、不改需求状态、不走需求/方案评审与返工；
- 存在活跃微调线程时，该需求的自动评审/自动合并/返工暂停（autoflow / jobs / webhooks 各自判断）；
- 微调期间 MR 保持 Draft + vega-fine-tune 标签，完成微调后去掉并交回现有 MR 流程；
- worktree 跨轮保留（ft-{thread_id}-{system_id}），每轮在最新分支内容上继续改。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import time
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from .bug_feedback import mr_target_branch
from .config import get_settings
from .crypto import decrypt, encrypt
from .db import sessionmaker
from .gitlab import GitlabClient, client_ctx
from .llm import am_user_key, build_claude_env, resolve_llm
from .models import (
    DevGroup,
    DevTask,
    FineTuneAttachment,
    FineTuneBranch,
    FineTuneEvent,
    FineTuneJob,
    FineTunePreview,
    FineTuneThread,
    FineTuneTurn,
    GroupMember,
    Person,
    Requirement,
    RequirementSystem,
    RunnerNode,
    RunnerTask,
    System,
    utcnow,
)
from .notify import merge_mentions, notify, project_owners
from .numbering import gen_session_id
from .person_links import gitlab_username_for
from .queue import enqueue

log = logging.getLogger(__name__)

FINE_TUNE_LABEL = "vega-fine-tune"
DRAFT_PREFIX = "Draft: "
HEARTBEAT_OFFLINE_S = 90
GITLAB_TIMEOUT_S = 8.0

# 复用开发任务的 Git 门禁与 AM 规则文案（不另起一套规则）
_GIT_RULES = """## Git 门禁（必须遵守）
- 只在当前分支上提交，不要切换/创建其他分支，不要 push（推送与 MR 由平台执行）
- 提交信息按 Angular 规范：<type>(<scope>): <subject>；主题用中文、命令式、句尾无句号
- 提交前先看仓库的 commitlint / .gitlab-ci.yml / .git/hooks 里的提交信息规则；仓库要求带 ID 时用 `ft` 或需求编号兜底
- 这是「人工调整」：只改与本轮批注/说明直接相关的文件，保持最小改动，不要重构无关代码
"""

_AM_RULES = """## 团队知识与技能（agent-memory）
- 系统提示里有 `<knowledge_tools>` / `<skill_tools>` / `<tdai_memory_tools>` 块时，严格按块里给的地址与请求头调用；没有这些块时不要自行探测 agent-memory 地址。
- 需要理解现有实现时优先用 code-review-graph MCP / LSP / Grep 定位源码，再修改。
"""


class FineTuneError(RuntimeError):
    """业务校验失败：路由层转 400/409。"""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


# ---------------------------------------------------------------------------
# 时间/小工具
# ---------------------------------------------------------------------------


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def iso(dt: datetime | None) -> str | None:
    d = _as_utc(dt)
    return d.isoformat() if d else None


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _normalize_labels(labels) -> list[str]:
    if isinstance(labels, str):
        return [x.strip() for x in labels.split(",") if x.strip()]
    if isinstance(labels, list):
        return [str(x).strip() for x in labels if str(x).strip()]
    return []


def _strip_draft(title: str) -> str:
    return title[7:] if title.lower().startswith("draft: ") else title


def _draft_title(title: str) -> str:
    if not title:
        return DRAFT_PREFIX
    return title if title.lower().startswith("draft:") else f"{DRAFT_PREFIX}{title}"


def _is_online(node: RunnerNode | None) -> bool:
    if not node:
        return False
    hb = _as_utc(node.last_heartbeat)
    return bool(hb and hb > utcnow() - timedelta(seconds=HEARTBEAT_OFFLINE_S))


# ---------------------------------------------------------------------------
# 预览签名 token（Gateway 与 API 共用）
# ---------------------------------------------------------------------------


def sign_preview_token(
    user_id: int,
    thread_id: int,
    system_id: int,
    kind: str,
    *,
    web_origin: str = "",
    ttl_s: int | None = None,
    now: float | None = None,
) -> str:
    """HMAC 签名 token：绑定 user+thread+system+kind+web_origin，短时有效，可按 preview 记录失效。"""
    s = get_settings()
    ttl = s.preview_token_ttl_s if ttl_s is None else ttl_s
    issued = int(now if now is not None else time.time())
    payload = {
        "u": int(user_id),
        "t": int(thread_id),
        "s": int(system_id),
        "k": kind,
        "o": web_origin or "",
        "iat": issued,
        "exp": issued + ttl,
        "n": uuid.uuid4().hex[:16],
    }
    body = (
        base64.urlsafe_b64encode(
            json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        )
        .decode("ascii")
        .rstrip("=")
    )
    sig = hmac.new(s.secret_key.encode("utf-8"), body.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"


def verify_preview_token(token: str | None, *, now: float | None = None) -> dict | None:
    """校验签名与过期时间；不合法返回 None。"""
    if not token or "." not in token:
        return None
    body, sig = token.rsplit(".", 1)
    s = get_settings()
    expect = hmac.new(s.secret_key.encode("utf-8"), body.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expect, sig):
        return None
    try:
        padded = body + "=" * (-len(body) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
    except Exception:  # noqa: BLE001 篡改/损坏一律视为无效
        return None
    if not isinstance(payload, dict):
        return None
    try:
        exp = int(payload.get("exp") or 0)
    except (TypeError, ValueError):
        return None
    ts = time.time() if now is None else now
    if exp <= ts:
        return None
    for key in ("u", "t", "s", "k"):
        if key not in payload:
            return None
    return payload


def preview_token_hash(token: str) -> str:
    return _sha256(token)


# ---------------------------------------------------------------------------
# 活跃线程 / 自动流暂停
# ---------------------------------------------------------------------------


async def has_active_fine_tune(db: AsyncSession, requirement_id: int | None) -> bool:
    if not requirement_id:
        return False
    hit = await db.scalar(
        select(FineTuneThread.id)
        .where(FineTuneThread.requirement_id == requirement_id, FineTuneThread.status == "active")
        .limit(1)
    )
    return hit is not None


async def active_thread_for_requirement(
    db: AsyncSession, requirement_id: int
) -> FineTuneThread | None:
    return await db.scalar(
        select(FineTuneThread)
        .where(FineTuneThread.requirement_id == requirement_id, FineTuneThread.status == "active")
        .order_by(FineTuneThread.id.desc())
        .limit(1)
    )


async def active_thread_for_mr(
    db: AsyncSession, system_id: int, mr_iid: int | None
) -> FineTuneThread | None:
    """某个 MR 是否处于活跃微调会话中（webhooks 暂停自动评审用）。"""
    if not mr_iid:
        return None
    branch = await db.scalar(
        select(FineTuneBranch)
        .where(FineTuneBranch.system_id == system_id, FineTuneBranch.mr_iid == mr_iid)
        .order_by(FineTuneBranch.id.desc())
        .limit(1)
    )
    if not branch:
        return None
    thread = await db.get(FineTuneThread, branch.thread_id)
    if thread and thread.status == "active":
        return thread
    return None


def mr_labels_include_fine_tune(mr: dict | None) -> bool:
    if not mr:
        return False
    return FINE_TUNE_LABEL in _normalize_labels(mr.get("labels"))


# ---------------------------------------------------------------------------
# 分支/MR 视图与可用性（只读：GET overview 不访问 GitLab）
# ---------------------------------------------------------------------------


async def linked_systems(db: AsyncSession, req: Requirement) -> list[System]:
    """需求关联的仓库：主仓固定在前，其余按 requirement_system。"""
    ids: list[int] = [req.system_id]
    rows = (
        await db.scalars(
            select(RequirementSystem.system_id)
            .where(RequirementSystem.requirement_id == req.id)
            .order_by(RequirementSystem.id)
        )
    ).all()
    for sid in rows:
        if sid not in ids:
            ids.append(sid)
    systems = (await db.scalars(select(System).where(System.id.in_(ids)))).all()
    by_id = {s.id: s for s in systems}
    return [by_id[i] for i in ids if i in by_id]


async def latest_dev_task(
    db: AsyncSession, req: Requirement, system_id: int
) -> DevTask | None:
    cond = DevTask.system_id == system_id
    if system_id == req.system_id:
        cond = or_(DevTask.system_id == system_id, DevTask.system_id.is_(None))
    return await db.scalar(
        select(DevTask)
        .where(
            DevTask.requirement_id == req.id,
            cond,
            or_(DevTask.branch.is_not(None), DevTask.mr_iid.is_not(None)),
        )
        .order_by(DevTask.id.desc())
        .limit(1)
    )


async def latest_ft_branch(
    db: AsyncSession,
    req_id: int,
    system_id: int,
    *,
    exclude_thread_id: int | None = None,
) -> FineTuneBranch | None:
    stmt = (
        select(FineTuneBranch)
        .join(FineTuneThread, FineTuneThread.id == FineTuneBranch.thread_id)
        .where(FineTuneThread.requirement_id == req_id, FineTuneBranch.system_id == system_id)
        .order_by(FineTuneBranch.id.desc())
        .limit(1)
    )
    if exclude_thread_id is not None:
        stmt = stmt.where(FineTuneBranch.thread_id != exclude_thread_id)
    return await db.scalar(stmt)


async def system_availability(
    db: AsyncSession, req: Requirement, system: System
) -> dict:
    task = await latest_dev_task(db, req, system.id)
    prev = await latest_ft_branch(db, req.id, system.id)
    has_dev = bool(task and (task.branch or task.mr_iid))
    usable = has_dev or prev is not None
    reason = ""
    if not usable:
        reason = "该系统尚无开发结果（没有已建分支或 MR 的开发任务）"
    branch = prev.branch if prev else (task.branch if task else None)
    mr_iid = prev.mr_iid if prev and prev.mr_iid else (task.mr_iid if task else None)
    mr_url = prev.mr_url if prev and prev.mr_url else (task.mr_url if task else None)
    mr_state = prev.mr_state if prev else ("open" if task and task.mr_iid else "new")
    if prev:
        source = "fine_tune"
        base_branch = prev.base_branch
        strategy = prev.strategy
    else:
        source = "dev_task"
        base_branch = mr_target_branch(req, system)
        strategy = "reuse_open" if task and task.mr_iid and not task.merged_at else "new_branch"
    return {
        "system_id": system.id,
        "system_name": system.name,
        "system_path": system.path,
        "usable": usable,
        "reason": reason,
        "source": source,
        "branch": branch,
        "base_branch": base_branch,
        "mr_iid": mr_iid,
        "mr_url": mr_url,
        "mr_state": mr_state,
        "strategy": strategy,
        "dev_task_id": task.id if task else None,
        "dev_task_code": task.code if task else None,
        "dev_task_status": task.status if task else None,
        "base_sha": prev.base_sha if prev else None,
        "last_sha": prev.last_sha if prev else None,
    }


async def requirement_availability(db: AsyncSession, req: Requirement) -> dict:
    systems = await linked_systems(db, req)
    items = [await system_availability(db, req, s) for s in systems]
    usable = [x for x in items if x["usable"]]
    can_start = bool(usable)
    reason = "" if can_start else "该需求尚无可用开发结果（需要至少一个开发任务已建分支或 MR）"
    thread = await active_thread_for_requirement(db, req.id)
    return {
        "systems": items,
        "can_start": can_start,
        "reason": reason,
        "active_thread_id": thread.id if thread else None,
    }


# ---------------------------------------------------------------------------
# GitLab 分支/MR 操作
# ---------------------------------------------------------------------------


def _gitlab_client(group: DevGroup | None) -> GitlabClient | None:
    if not group or not group.gitlab_base_url or not group.gitlab_token_enc:
        return None
    token = decrypt(get_settings().secret_key, group.gitlab_token_enc)
    if not token:
        return None
    return GitlabClient(group.gitlab_base_url, token)


async def _gl_call(factory, label: str):
    """短超时 GitLab 查询；失败/超时返回 None（不阻塞创建/派发）。"""
    try:
        return await asyncio.wait_for(factory(), timeout=GITLAB_TIMEOUT_S)
    except asyncio.TimeoutError:
        log.warning("GitLab %s 超时（>%.1fs），按降级处理", label, GITLAB_TIMEOUT_S)
        return None
    except Exception:  # noqa: BLE001
        log.warning("GitLab %s 失败，按降级处理", label, exc_info=True)
        return None


async def _next_branch_name(
    db: AsyncSession,
    req: Requirement,
    gl: GitlabClient | None,
    client,
    project: System,
    *,
    start: int = 1,
) -> str:
    used = set(
        (
            await db.scalars(
                select(FineTuneBranch.branch)
                .join(FineTuneThread, FineTuneThread.id == FineTuneBranch.thread_id)
                .where(FineTuneThread.requirement_id == req.id)
            )
        ).all()
    )
    n = max(1, start)
    for _ in range(100):
        name = f"fine-tune/{req.code}/f{n}"
        if name in used:
            n += 1
            continue
        if gl is not None and client is not None:
            exists = await _gl_call(
                lambda: gl.branch_exists(client, project.gitlab_project_id, name),
                f"检查分支 {name} 是否存在",
            )
            if exists:
                used.add(name)
                n += 1
                continue
        return name
    raise FineTuneError(f"无法分配人工调整分支名（fine-tune/{req.code}/fN 已用尽）", 500)


def _branch_seq(branch: str | None) -> int:
    if not branch:
        return 1
    suffix = branch.rsplit("/", 1)[-1]
    if suffix.startswith("f") and suffix[1:].isdigit():
        return int(suffix[1:]) + 1
    return 1


async def ensure_draft_label(
    gl: GitlabClient | None,
    client,
    project: System,
    branch: FineTuneBranch,
    *,
    req: Requirement | None = None,
) -> dict | None:
    """把微调中的 MR 设为 Draft 并加 vega-fine-tune 标签（幂等，失败只告警）。"""
    if not gl or client is None or not branch.mr_iid:
        return None
    try:
        detail = await gl.mr_detail(client, project.gitlab_project_id, branch.mr_iid)
    except Exception:  # noqa: BLE001
        log.warning("读取 MR !%s 失败（标记 Draft/标签跳过）", branch.mr_iid, exc_info=True)
        return None
    state = detail.get("state")
    if state and state != "opened":
        branch.mr_state = state
        return detail
    branch.mr_state = "open"
    title = detail.get("title") or ""
    labels = _normalize_labels(detail.get("labels"))
    new_title = _draft_title(title)
    new_labels = labels if FINE_TUNE_LABEL in labels else [*labels, FINE_TUNE_LABEL]
    if new_title != title or len(new_labels) != len(labels):
        try:
            updated = await gl.update_mr(
                client,
                project.gitlab_project_id,
                branch.mr_iid,
                title=new_title,
                labels=",".join(new_labels),
            )
            branch.mr_url = updated.get("web_url") or branch.mr_url
            return updated
        except Exception:  # noqa: BLE001
            log.warning("更新 MR !%s 为 Draft+标签失败", branch.mr_iid, exc_info=True)
    return detail


async def remove_draft_label(
    gl: GitlabClient | None,
    client,
    project: System,
    mr_iid: int | None,
    *,
    mr_state: str | None = None,
) -> tuple[str, str | None]:
    """完成微调：去 Draft 前缀与 vega-fine-tune 标签。返回 (最终状态, mr_url)。"""
    if not gl or client is None or not mr_iid:
        return mr_state or "", None
    try:
        detail = await gl.mr_detail(client, project.gitlab_project_id, mr_iid)
    except Exception:  # noqa: BLE001
        log.warning("完成微调读取 MR !%s 失败", mr_iid, exc_info=True)
        return mr_state or "", None
    state = detail.get("state") or mr_state or ""
    if state != "opened":
        return state, detail.get("web_url")
    title = detail.get("title") or ""
    labels = _normalize_labels(detail.get("labels"))
    new_title = _strip_draft(title)
    new_labels = [x for x in labels if x != FINE_TUNE_LABEL]
    if new_title != title or len(new_labels) != len(labels):
        try:
            updated = await gl.update_mr(
                client,
                project.gitlab_project_id,
                mr_iid,
                title=new_title,
                labels=",".join(new_labels),
            )
            return "open", updated.get("web_url") or detail.get("web_url")
        except Exception:  # noqa: BLE001
            log.warning("完成微调更新 MR !%s 失败", mr_iid, exc_info=True)
    return "open", detail.get("web_url")


async def _merge_base_sha(
    gl: GitlabClient | None,
    client,
    project: System,
    detail: dict | None,
    *,
    target_branch: str,
    fallback: str | None,
) -> str | None:
    """已合并/关闭时的起点：优先 MR head/merge sha，再分支 head，最后目标分支当前 head。"""
    if detail:
        for key in ("merge_commit_sha", "squash_commit_sha", "sha"):
            if detail.get(key):
                return str(detail[key])
    if fallback:
        return fallback
    if gl is not None and client is not None:
        sha = await _gl_call(
            lambda: gl.branch_head_sha(client, project.gitlab_project_id, target_branch),
            f"取 {project.path}@{target_branch} head",
        )
        if sha:
            return sha
    return None


async def plan_thread_branch(
    db: AsyncSession,
    thread: FineTuneThread,
    req: Requirement,
    project: System,
    group: DevGroup | None,
) -> FineTuneBranch:
    """按方案第 5 节为线程×系统选择分支与 MR 策略，并落 fine_tune_branch。"""
    gl = _gitlab_client(group)
    row: FineTuneBranch | None = None
    ctx = client_ctx() if gl is not None else _null_ctx()
    async with ctx as client:
        prev = await latest_ft_branch(db, req.id, project.id, exclude_thread_id=thread.id)
        if prev is not None:
            detail = None
            if prev.mr_iid and gl is not None:
                detail = await _gl_call(
                    lambda: gl.mr_detail(client, project.gitlab_project_id, prev.mr_iid),
                    f"查询微调 MR !{prev.mr_iid} 状态",
                )
            state = (detail or {}).get("state") or prev.mr_state
            if prev.mr_iid and state == "opened":
                row = FineTuneBranch(
                    thread_id=thread.id,
                    system_id=project.id,
                    branch=prev.branch,
                    base_branch=prev.base_branch,
                    base_sha=prev.base_sha,
                    mr_iid=prev.mr_iid,
                    mr_url=(detail or {}).get("web_url") or prev.mr_url,
                    mr_state="open",
                    last_sha=prev.last_sha,
                    strategy="reuse_open",
                    claude_session_id=gen_session_id(),
                )
                await ensure_draft_label(gl, client, project, row, req=req)
            else:
                target = (detail or {}).get("target_branch") or prev.base_branch or mr_target_branch(req, project)
                base_sha = await _merge_base_sha(
                    gl,
                    client,
                    project,
                    detail,
                    target_branch=target,
                    fallback=prev.last_sha,
                )
                name = await _next_branch_name(
                    db, req, gl, client, project, start=_branch_seq(prev.branch)
                )
                row = FineTuneBranch(
                    thread_id=thread.id,
                    system_id=project.id,
                    branch=name,
                    base_branch=target,
                    base_sha=base_sha,
                    mr_state="new",
                    strategy="new_branch",
                    claude_session_id=gen_session_id(),
                )
        else:
            task = await latest_dev_task(db, req, project.id)
            if task is None or (not task.branch and not task.mr_iid):
                raise FineTuneError(
                    f"系统 {project.name} 尚无开发结果（没有已建分支或 MR 的开发任务）"
                )
            detail = None
            if task.mr_iid and gl is not None:
                detail = await _gl_call(
                    lambda: gl.mr_detail(client, project.gitlab_project_id, task.mr_iid),
                    f"查询原 MR !{task.mr_iid} 状态",
                )
            state = (detail or {}).get("state")
            if state is None:
                # GitLab 不可达/无凭据：按本地 DevTask 状态推断
                if task.merged_at or task.status == "done":
                    state = "merged"
                elif task.mr_iid:
                    state = "opened"
                else:
                    state = "closed"
            target = (
                (detail or {}).get("target_branch")
                or mr_target_branch(req, project)
                or project.default_branch
            )
            if state == "opened":
                source = (detail or {}).get("source_branch") or task.branch or ""
                if not source:
                    raise FineTuneError("原开发 MR 缺少源分支，无法继续人工调整", 409)
                row = FineTuneBranch(
                    thread_id=thread.id,
                    system_id=project.id,
                    branch=source,
                    base_branch=target,
                    base_sha=(detail or {}).get("sha"),
                    mr_iid=task.mr_iid,
                    mr_url=(detail or {}).get("web_url") or task.mr_url,
                    mr_state="open",
                    strategy="reuse_open",
                    claude_session_id=gen_session_id(),
                )
                await ensure_draft_label(gl, client, project, row, req=req)
            elif state == "merged":
                base_sha = await _merge_base_sha(
                    gl, client, project, detail, target_branch=target, fallback=None
                )
                if not base_sha and task.branch and gl is not None:
                    base_sha = await _gl_call(
                        lambda: gl.branch_head_sha(client, project.gitlab_project_id, task.branch),
                        f"取原分支 {task.branch} head",
                    )
                name = await _next_branch_name(db, req, gl, client, project, start=1)
                row = FineTuneBranch(
                    thread_id=thread.id,
                    system_id=project.id,
                    branch=name,
                    base_branch=target,
                    base_sha=base_sha,
                    mr_state="new",
                    strategy="new_branch",
                    claude_session_id=gen_session_id(),
                )
            else:
                # closed 未合并：从原分支 HEAD 拉 fine-tune/{code}/f1，保留上次成果
                base_sha = (detail or {}).get("sha") or None
                if not base_sha and task.branch and gl is not None:
                    base_sha = await _gl_call(
                        lambda: gl.branch_head_sha(client, project.gitlab_project_id, task.branch),
                        f"取原分支 {task.branch} head",
                    )
                name = await _next_branch_name(db, req, gl, client, project, start=1)
                row = FineTuneBranch(
                    thread_id=thread.id,
                    system_id=project.id,
                    branch=name,
                    base_branch=target,
                    base_sha=base_sha,
                    mr_state="new",
                    strategy="new_branch",
                    claude_session_id=gen_session_id(),
                )
    db.add(row)
    await db.flush()
    return row


class _null_ctx:
    async def __aenter__(self):
        return None

    async def __aexit__(self, *exc):
        return False


async def refresh_branch_for_turn(
    db: AsyncSession,
    thread: FineTuneThread,
    req: Requirement,
    project: System,
    group: DevGroup | None,
    branch: FineTuneBranch,
) -> FineTuneBranch:
    """每轮派发前刷新分支状态：原 MR 若中途被合并/关闭，下一轮自动切 f{n+1}。"""
    gl = _gitlab_client(group)
    if gl is None or not branch.mr_iid:
        return branch
    async with client_ctx() as client:
        detail = await _gl_call(
            lambda: gl.mr_detail(client, project.gitlab_project_id, branch.mr_iid),
            f"刷新微调 MR !{branch.mr_iid} 状态",
        )
        if not detail:
            return branch
        state = detail.get("state")
        if state == "opened":
            branch.mr_state = "open"
            await ensure_draft_label(gl, client, project, branch, req=req)
            return branch
        if state in ("merged", "closed"):
            target = detail.get("target_branch") or branch.base_branch or mr_target_branch(req, project)
            base_sha = await _merge_base_sha(
                gl,
                client,
                project,
                detail if state == "merged" else None,
                target_branch=target,
                fallback=branch.last_sha,
            )
            name = await _next_branch_name(
                db, req, gl, client, project, start=_branch_seq(branch.branch)
            )
            log.info(
                "fine-tune branch %s MR !%s %s -> switch to %s",
                branch.branch,
                branch.mr_iid,
                state,
                name,
            )
            branch.branch = name
            branch.base_branch = target
            branch.base_sha = base_sha
            branch.mr_iid = None
            branch.mr_url = None
            branch.mr_state = "new"
            branch.strategy = "new_branch"
            branch.last_sha = None
        else:
            branch.mr_state = state or branch.mr_state
    return branch


# ---------------------------------------------------------------------------
# Prompt
# ---------------------------------------------------------------------------


def _format_annotation(index: int, ann: dict) -> str:
    kind = ann.get("kind") or ("api" if ann.get("method") or ann.get("path") else "element")
    if kind == "api":
        fields = [
            ("类型", "接口标注"),
            ("method", ann.get("method")),
            ("path", ann.get("path")),
            ("request_body", ann.get("request_body")),
            ("expected", ann.get("expected")),
            ("actual", ann.get("actual")),
            ("status", ann.get("status")),
            ("log_excerpt", ann.get("log_excerpt")),
            ("note", ann.get("note")),
        ]
    elif kind == "page":
        fields = [
            ("类型", "页面引用"),
            ("route", ann.get("route")),
            ("url", ann.get("url")),
            ("note", ann.get("note")),
        ]
    else:
        fields = [
            ("类型", "页面元素标注"),
            ("route", ann.get("route")),
            ("url", ann.get("url")),
            ("selector", ann.get("selector")),
            ("xpath", ann.get("xpath")),
            ("tag", ann.get("tag")),
            ("text", ann.get("text")),
            ("outer_html", ann.get("outer_html")),
            ("rect", ann.get("rect")),
            ("viewport", ann.get("viewport")),
            ("screenshot", ann.get("screenshot")),
            ("note", ann.get("note")),
        ]
    lines = [f"[批注 {index}]"]
    for key, val in fields:
        if val is None or val == "":
            continue
        if isinstance(val, (dict, list)):
            val = json.dumps(val, ensure_ascii=False)
        text = str(val)
        if len(text) > 2000:
            text = text[:2000] + "…（截断）"
        lines.append(f"- {key}: {text}")
    return "\n".join(lines)


def build_fine_tune_prompt(
    *,
    req: Requirement,
    project: System,
    branch: FineTuneBranch,
    content: str,
    annotations: list[dict],
    recent_turns: list[FineTuneTurn],
    attachments: list[dict],
) -> str:
    """每轮都写清：微调定位/分支/base/标注/最近对话摘要/最小改动/跑测试/commit。"""
    ann_text = "\n\n".join(_format_annotation(i + 1, a) for i, a in enumerate(annotations or []))
    history_lines = []
    for t in recent_turns[-8:]:
        who = "用户" if t.role == "user" else "AI"
        text = (t.content or "").strip()
        if len(text) > 800:
            text = text[:800] + "…"
        if text:
            history_lines.append(f"{who}：{text}")
    history = "\n".join(history_lines) or "（无）"
    att_text = (
        "\n".join(f"- {a.get('filename')}（{a.get('mime')}，{a.get('size')} bytes）" for a in attachments)
        if attachments
        else "（无）"
    )
    base_line = f"，起点提交 {branch.base_sha}" if branch.base_sha else ""
    return f"""你正在进行「人工调整」：在上一轮 AI 开发/人工调整的结果上做小幅定向修改。

## 人工调整定位
- 需求：{req.code}《{req.title}》（不新建需求、不改需求状态）
- 系统：{project.name}（{project.path}）
- 当前分支：{branch.branch}（目标分支 {branch.base_branch}{base_line}）
- 策略：{"继续原开发/人工调整分支并更新原 MR" if branch.strategy == "reuse_open" else "在 fine-tune 新分支上提交并开新的 Draft MR"}
- 工作区：已为你准备好人工调整 worktree，跨轮保留；请直接在当前目录修改，不要切换/创建分支，不要 push。

{_GIT_RULES}
{_AM_RULES}
## 本轮用户说明
{content or "（见批注）"}

## 本轮标注上下文（页面元素 / 页面引用 / 接口期望 vs 实际）
{ann_text or "（无标注）"}

## 本轮附件
{att_text}

## 最近对话摘要（含此前轮次，供接续）
{history}

## 要求
1. 这是人工调整不是重做：只改与上述说明/标注直接相关的文件，保持最小改动，不要重构无关代码。
2. 元素标注请结合 route/selector/text/outer_html 定位源码组件；页面引用表示用户当前所指页面，请结合 route/url 定位对应路由与页面；接口标注请核对后端实现与期望差异，并补充/更新相关测试。
3. 改完请运行相关测试/构建（或 preview_config.test_cmd），确认通过。
4. 完成后 git commit 提交所有改动（遵守上面的 Git 门禁）；不要 push，平台会推送并更新/创建 Draft MR。
"""


# ---------------------------------------------------------------------------
# 线程与消息
# ---------------------------------------------------------------------------


def thread_to_out(t: FineTuneThread) -> dict:
    return {
        "id": t.id,
        "requirement_id": t.requirement_id,
        "title": t.title,
        "status": t.status,
        "created_by": t.created_by,
        "created_at": iso(t.created_at),
        "updated_at": iso(t.updated_at),
    }


def preview_capability(project: System | None) -> tuple[bool, str | None]:
    """系统是否可启动前端预览：显式 frontend.cmd 或留空走 runner 自动识别；
    只配置了 backend 等非前端项时明确禁止，避免把后端系统误当预览目标。"""
    if project is None:
        return False, "系统不存在"
    cfg = project.preview_config if isinstance(project.preview_config, dict) else {}
    fe = cfg.get("frontend")
    if isinstance(fe, dict) and (fe.get("cmd") or fe.get("command")):
        return True, None
    if "frontend" in cfg:
        return False, "系统预览配置缺少 frontend.cmd，无法启动前端预览"
    if [k for k in cfg if k not in ("frontend", "test_cmd")]:
        return False, "该系统未配置前端预览（preview_config.frontend），不支持启动预览"
    return True, None


def branch_to_out(b: FineTuneBranch, project: System | None = None) -> dict:
    out = {
        "id": b.id,
        "thread_id": b.thread_id,
        "system_id": b.system_id,
        "branch": b.branch,
        "base_branch": b.base_branch,
        "base_sha": b.base_sha,
        "mr_iid": b.mr_iid,
        "mr_url": b.mr_url,
        "mr_state": b.mr_state,
        "last_sha": b.last_sha,
        "strategy": b.strategy,
        "runner_id": b.runner_id,
    }
    if project is not None:
        previewable, reason = preview_capability(project)
        out.update(
            {
                "system_name": project.name,
                "previewable": previewable,
                "preview_unavailable_reason": reason,
            }
        )
    return out


def job_to_out(j: FineTuneJob, system_name: str | None = None) -> dict:
    return {
        "id": j.id,
        "turn_id": j.turn_id,
        "thread_id": j.thread_id,
        "system_id": j.system_id,
        "system_name": system_name,
        "runner_task_id": j.runner_task_id,
        "branch": j.branch,
        "base_sha": j.base_sha,
        "status": j.status,
        "commit_sha": j.commit_sha,
        "mr_iid": j.mr_iid,
        "mr_url": j.mr_url,
        "changed_files": j.changed_files or [],
        "test_summary": j.test_summary,
        "result_text": j.result_text,
        "error": j.error,
        "created_at": iso(j.created_at),
        "updated_at": iso(j.updated_at),
    }


def turn_to_out(t: FineTuneTurn, jobs: list[FineTuneJob], system_names: dict[int, str]) -> dict:
    return {
        "id": t.id,
        "thread_id": t.thread_id,
        "seq": t.seq,
        "role": t.role,
        "content": t.content,
        "annotations": t.annotations or [],
        "target_systems": t.target_systems or [],
        "status": t.status,
        "error": t.error,
        "author_id": t.author_id,
        "created_at": iso(t.created_at),
        "jobs": [job_to_out(j, system_names.get(j.system_id)) for j in jobs],
    }


def attachment_to_out(a: FineTuneAttachment) -> dict:
    return {
        "id": a.id,
        "filename": a.filename,
        "mime": a.mime,
        "size": a.size,
        "turn_id": a.turn_id,
    }


async def create_thread(
    db: AsyncSession,
    req: Requirement,
    me: Person,
    *,
    title: str | None = None,
    system_ids: list[int] | None = None,
) -> FineTuneThread:
    avail = await requirement_availability(db, req)
    if not avail["can_start"]:
        raise FineTuneError(avail["reason"] or "尚无可用开发结果")
    usable = {x["system_id"]: x for x in avail["systems"] if x["usable"]}
    requested = list(dict.fromkeys(system_ids or []))
    chosen_ids = requested if requested else list(usable.keys())
    chosen_ids = [sid for sid in chosen_ids if sid in usable]
    if not chosen_ids:
        raise FineTuneError("所选系统没有可用开发结果")
    thread = FineTuneThread(
        requirement_id=req.id,
        title=(title or f"{req.title} 人工调整").strip()[:256] or "人工调整",
        status="active",
        created_by=me.id,
    )
    db.add(thread)
    await db.flush()
    systems = {s.id: s for s in await linked_systems(db, req)}
    for sid in chosen_ids:
        project = systems.get(sid)
        if not project:
            continue
        group = await db.get(DevGroup, project.group_id)
        await plan_thread_branch(db, thread, req, project, group)
    await db.commit()
    await db.refresh(thread)
    return thread


async def thread_detail(db: AsyncSession, thread: FineTuneThread) -> dict:
    turns = (
        await db.scalars(
            select(FineTuneTurn)
            .where(FineTuneTurn.thread_id == thread.id)
            .order_by(FineTuneTurn.seq, FineTuneTurn.id)
        )
    ).all()
    jobs = (
        await db.scalars(
            select(FineTuneJob)
            .where(FineTuneJob.thread_id == thread.id)
            .order_by(FineTuneJob.id)
        )
    ).all()
    branches = (
        await db.scalars(
            select(FineTuneBranch).where(FineTuneBranch.thread_id == thread.id).order_by(FineTuneBranch.id)
        )
    ).all()
    previews = (
        await db.scalars(
            select(FineTunePreview)
            .where(FineTunePreview.thread_id == thread.id)
            .order_by(FineTunePreview.id)
        )
    ).all()
    atts = (
        await db.scalars(
            select(FineTuneAttachment)
            .where(FineTuneAttachment.thread_id == thread.id)
            .order_by(FineTuneAttachment.id)
        )
    ).all()
    # events by turn
    evts = (
        await db.scalars(
            select(FineTuneEvent)
            .where(FineTuneEvent.thread_id == thread.id)
            .order_by(FineTuneEvent.runner_task_id, FineTuneEvent.seq)
        )
    ).all()
    sys_ids = {b.system_id for b in branches}
    systems = (
        await db.scalars(select(System).where(System.id.in_(sys_ids or {0})))
    ).all()
    names = {s.id: s.name for s in systems}
    system_map = {s.id: s for s in systems}
    branches_out = [branch_to_out(b, system_map.get(b.system_id)) for b in branches]
    jobs_by_turn: dict[int, list[FineTuneJob]] = {}
    for j in jobs:
        jobs_by_turn.setdefault(j.turn_id, []).append(j)
    evts_by_turn: dict[int, list[dict]] = {}
    for e in evts:
        if e.turn_id is not None:
            evts_by_turn.setdefault(e.turn_id, []).append(_event_out(e))
    atts_by_turn: dict[int, list[dict]] = {}
    for a in atts:
        if a.turn_id is not None:
            atts_by_turn.setdefault(a.turn_id, []).append(attachment_to_out(a))
    return {
        **thread_to_out(thread),
        "turns": [
            {
                **turn_to_out(t, jobs_by_turn.get(t.id, []), names),
                "events": evts_by_turn.get(t.id, []),
                "attachments": atts_by_turn.get(t.id, []),
            }
            for t in turns
        ],
        "branches": branches_out,
        "branches_detail": branches_out,
        "previews": [preview_to_out(p, names.get(p.system_id)) for p in previews],
        "attachments": [attachment_to_out(a) for a in atts],
    }


def _event_out(e: FineTuneEvent) -> dict:
    if (e.payload or {}).get("kind"):
        return e.payload
    return {**(e.payload or {}), "kind": "raw", "event": e.payload}


def preview_to_out(p: FineTunePreview, system_name: str | None = None) -> dict:
    return {
        "id": p.id,
        "thread_id": p.thread_id,
        "system_id": p.system_id,
        "system_name": system_name,
        "kind": p.kind,
        "public_port": p.public_port,
        "internal_port": p.internal_port,
        "status": p.status,
        "command": p.command,
        "error": p.error,
        "log_tail": p.log_tail,
        "last_active_at": iso(p.last_active_at),
        "updated_at": iso(p.updated_at),
    }


async def _pick_runner(db: AsyncSession, branch: FineTuneBranch, *, offline_msg: str) -> RunnerNode:
    if branch.runner_id:
        node = await db.get(RunnerNode, branch.runner_id)
        if not _is_online(node):
            raise FineTuneError(offline_msg, 409)
        return node
    cutoff = utcnow() - timedelta(seconds=HEARTBEAT_OFFLINE_S)
    node = await db.scalar(
        select(RunnerNode)
        .where(RunnerNode.last_heartbeat > cutoff)
        .order_by(RunnerNode.id)
        .limit(1)
    )
    if not node:
        raise FineTuneError("没有在线的 Runner 节点", 409)
    branch.runner_id = node.id
    return node


async def send_message(
    db: AsyncSession,
    req: Requirement,
    thread: FineTuneThread,
    me: Person,
    *,
    content: str,
    annotations: list[dict],
    attachment_ids: list[int],
    system_ids: list[int],
) -> dict:
    if thread.status != "active":
        raise FineTuneError("人工调整线程已结束，不能再发送消息", 409)
    running = await db.scalar(
        select(FineTuneTurn.id)
        .where(
            FineTuneTurn.thread_id == thread.id,
            FineTuneTurn.role == "user",
            FineTuneTurn.status == "running",
        )
        .limit(1)
    )
    if running is not None:
        raise FineTuneError("当前回合仍在运行，请等待完成或先取消", 409)

    branches = (
        await db.scalars(
            select(FineTuneBranch).where(FineTuneBranch.thread_id == thread.id).order_by(FineTuneBranch.id)
        )
    ).all()
    branch_by_system = {b.system_id: b for b in branches}
    ids = list(dict.fromkeys(system_ids)) if system_ids else list(branch_by_system.keys())
    missing = [sid for sid in ids if sid not in branch_by_system]
    if missing or not ids:
        raise FineTuneError("所选系统不在该人工调整线程内")
    if len(ids) > 1 and not system_ids:
        # 默认本轮只动主/首个系统，避免无谓多仓改动；显式 system_ids 才多仓
        ids = [ids[0]]

    # 附件校验：必须本线程上传且未绑定
    atts_meta: list[FineTuneAttachment] = []
    if attachment_ids:
        att_ids = list(dict.fromkeys(attachment_ids))
        rows = (
            await db.scalars(select(FineTuneAttachment).where(FineTuneAttachment.id.in_(att_ids)))
        ).all()
        by_id = {a.id: a for a in rows}
        for aid in att_ids:
            a = by_id.get(aid)
            if not a or a.thread_id != thread.id or a.turn_id is not None or a.uploaded_by != me.id:
                raise FineTuneError("附件不存在或已发送")
            atts_meta.append(a)

    max_seq = (
        await db.scalar(select(func.max(FineTuneTurn.seq)).where(FineTuneTurn.thread_id == thread.id))
        or 0
    )
    turn = FineTuneTurn(
        thread_id=thread.id,
        seq=max_seq + 1,
        role="user",
        content=content,
        annotations=annotations,
        target_systems=ids,
        status="running",
        author_id=me.id,
    )
    db.add(turn)
    await db.flush()
    for a in atts_meta:
        a.turn_id = turn.id
    if atts_meta:
        await db.flush()

    recent = (
        await db.scalars(
            select(FineTuneTurn)
            .where(FineTuneTurn.thread_id == thread.id, FineTuneTurn.id != turn.id)
            .order_by(FineTuneTurn.seq.desc())
            .limit(8)
        )
    ).all()
    recent = list(reversed(recent))

    person = await db.get(Person, thread.created_by) or me
    jobs_out: list[dict] = []
    for sid in ids:
        branch = branch_by_system[sid]
        project = await db.get(System, sid)
        if not project:
            continue
        group = await db.get(DevGroup, project.group_id)
        branch = await refresh_branch_for_turn(db, thread, req, project, group, branch)
        node = await _pick_runner(
            db, branch, offline_msg="人工调整所在 Runner 节点已离线，无法继续执行"
        )
        gl = _gitlab_client(group)
        if gl is None or not group.gitlab_base_url:
            raise FineTuneError("研发组未配置 GitLab，无法派发人工调整", 400)

        previous_jobs = await db.scalar(
            select(func.count(FineTuneJob.id)).where(
                FineTuneJob.thread_id == thread.id,
                FineTuneJob.system_id == sid,
                FineTuneJob.runner_task_id.is_not(None),
                FineTuneJob.id != 0,
            )
        )
        resume = bool(previous_jobs)
        session_id = branch.claude_session_id or gen_session_id()
        branch.claude_session_id = session_id

        prompt = build_fine_tune_prompt(
            req=req,
            project=project,
            branch=branch,
            content=content,
            annotations=annotations,
            recent_turns=recent,
            attachments=[attachment_to_out(a) for a in atts_meta],
        )
        target = resolve_llm(person, group)
        gm = await db.scalar(
            select(GroupMember).where(
                GroupMember.group_id == group.id, GroupMember.person_id == person.id
            )
        )
        env = build_claude_env(
            target,
            team_id=project.am_team_id or group.am_team_id,
            agent_id=project.am_agent_id or (gm.am_agent_id if gm else None),
            user_key=am_user_key(person),
            conversation_id=session_id,
        )
        token = decrypt(get_settings().secret_key, group.gitlab_token_enc) if group.gitlab_token_enc else None
        if not token:
            raise FineTuneError("研发组 GitLab token 缺失", 400)
        git_http_url = f"{group.gitlab_base_url.rstrip('/')}/{project.path}.git"
        existing_branch = branch.strategy == "reuse_open" or branch.last_sha is not None
        payload = {
            "fine_tune_job_id": 0,  # 下面 flush 后回填
            "thread_id": thread.id,
            "turn_id": turn.id,
            "system_id": sid,
            "requirement_id": req.id,
            "requirement_code": req.code,
            "requirement_title": req.title,
            "session_id": session_id,
            "resume": resume,
            "prompt": prompt,
            "mode": "fine_tune",
            "branch": branch.branch,
            "base_branch": branch.base_branch,
            "base_sha": branch.last_sha or branch.base_sha,
            "existing_branch": existing_branch,
            "strategy": branch.strategy,
            "git_http_url": git_http_url,
            "default_branch": project.default_branch,
            "preview_config": project.preview_config or {},
            "attachments": [
                {"id": a.id, "filename": a.filename, "mime": a.mime, "size": a.size}
                for a in atts_meta
            ],
            "sticky_runner_id": node.id,
        }
        job = FineTuneJob(
            turn_id=turn.id,
            thread_id=thread.id,
            system_id=sid,
            branch=branch.branch,
            base_sha=branch.last_sha or branch.base_sha,
            status="queued",
        )
        db.add(job)
        await db.flush()
        payload["fine_tune_job_id"] = job.id
        task = await enqueue(
            db,
            type="fine_tune_turn",
            payload=payload,
            secrets={"claude_env": env, "git_token": token},
            requirement_id=req.id,
            status="queued",
            commit=False,
        )
        job.runner_task_id = task.id
        jobs_out.append({"job_id": job.id, "system_id": sid, "task_id": task.id})
    await db.commit()
    return {"turn_id": turn.id, "jobs": jobs_out}


async def cancel_active_turn(
    db: AsyncSession, thread: FineTuneThread, req: Requirement
) -> dict:
    turn = await db.scalar(
        select(FineTuneTurn)
        .where(
            FineTuneTurn.thread_id == thread.id,
            FineTuneTurn.role == "user",
            FineTuneTurn.status == "running",
        )
        .order_by(FineTuneTurn.id.desc())
        .limit(1)
    )
    if not turn:
        return {"cancelled": False}
    jobs = (
        await db.scalars(select(FineTuneJob).where(FineTuneJob.turn_id == turn.id))
    ).all()
    for job in jobs:
        if job.status in ("queued", "running"):
            job.status = "cancelled"
            job.error = "用户取消"
        if job.runner_task_id:
            task = await db.get(RunnerTask, job.runner_task_id)
            if task and task.status in ("queued", "claimed", "running"):
                task.status = "cancelled"
                task.finished_at = utcnow()
    turn.status = "failed"
    turn.error = "用户取消"
    max_seq = (
        await db.scalar(select(func.max(FineTuneTurn.seq)).where(FineTuneTurn.thread_id == thread.id))
        or turn.seq
    )
    msg = FineTuneTurn(
        thread_id=thread.id,
        seq=max_seq + 1,
        role="assistant",
        content="已取消当前人工调整回合。",
        status="done",
    )
    db.add(msg)
    await db.flush()
    _publish_ft(req.id, {"type": "ft_turn_done", "thread_id": thread.id, "turn_id": turn.id, "cancelled": True})
    await db.commit()
    return {"cancelled": True, "turn_id": turn.id}


async def finish_thread(
    db: AsyncSession, req: Requirement, thread: FineTuneThread, me: Person
) -> dict:
    """完成微调：停预览、MR 去 Draft/去标签、恢复自动流；需求状态不变。"""
    message = await cancel_active_turn(db, thread, req)
    thread.status = "finished"
    thread.updated_at = utcnow()
    # 停掉所有活跃预览
    previews = (
        await db.scalars(
            select(FineTunePreview).where(
                FineTunePreview.thread_id == thread.id,
                FineTunePreview.status.in_(("starting", "running")),
            )
        )
    ).all()
    for p in previews:
        await stop_preview(db, req, thread, p, stop_runner=True)
    # MR 去 Draft + 去标签（已合并/已关闭的不再处理）
    branches = (
        await db.scalars(select(FineTuneBranch).where(FineTuneBranch.thread_id == thread.id))
    ).all()
    results = []
    for branch in branches:
        project = await db.get(System, branch.system_id)
        group = await db.get(DevGroup, project.group_id) if project else None
        gl = _gitlab_client(group)
        if gl is not None and branch.mr_iid and project is not None:
            async with client_ctx() as client:
                state, url = await remove_draft_label(
                    gl, client, project, branch.mr_iid, mr_state=branch.mr_state
                )
            branch.mr_state = state or branch.mr_state
            if url:
                branch.mr_url = url
        results.append({"system_id": branch.system_id, "branch": branch.branch, "mr_iid": branch.mr_iid, "mr_state": branch.mr_state})
    await db.commit()
    _publish_ft(req.id, {"type": "ft_thread_finished", "thread_id": thread.id})
    return {"finished": True, "cancelled_active_turn": message.get("cancelled", False), "branches": results}


# ---------------------------------------------------------------------------
# 预览管理
# ---------------------------------------------------------------------------


def _public_preview_host(request_host: str | None = None) -> str:
    s = get_settings()
    if s.preview_public_host:
        return s.preview_public_host
    if request_host:
        return request_host.split(":")[0]
    return "127.0.0.1"


def build_preview_url(public_host: str, public_port: int, token: str) -> str:
    return f"http://{public_host}:{public_port}/?__vega_token={quote(token)}"


async def _allocate_public_port(db: AsyncSession, exclude_id: int | None = None) -> int:
    s = get_settings()
    used = set(
        (
            await db.scalars(
                select(FineTunePreview.public_port).where(
                    FineTunePreview.status.in_(("starting", "running", "stopping"))
                )
            )
        ).all()
    )
    for port in range(s.preview_port_start, s.preview_port_end + 1):
        if port not in used:
            return port
    raise FineTuneError("预览端口段已用满，请先停止其他预览", 503)


async def start_preview(
    db: AsyncSession,
    req: Requirement,
    thread: FineTuneThread,
    me: Person,
    *,
    kind: str,
    system_id: int | None,
    public_host: str,
    web_origin: str,
) -> dict:
    if kind != "frontend":
        raise FineTuneError("预览类型仅支持 frontend")
    if thread.status != "active":
        raise FineTuneError("人工调整线程已结束，不能启动预览", 409)
    branches = (
        await db.scalars(
            select(FineTuneBranch).where(FineTuneBranch.thread_id == thread.id).order_by(FineTuneBranch.id)
        )
    ).all()
    if not branches:
        raise FineTuneError("该线程还没有分支记录")
    branch = next((b for b in branches if b.system_id == system_id), None)
    if branch is None:
        raise FineTuneError("请选择属于该线程的系统后再启动预览（system_id 无效）", 400)
    project = await db.get(System, branch.system_id)
    if not project:
        raise FineTuneError("系统不存在", 404)
    previewable, unavailable = preview_capability(project)
    if not previewable:
        raise FineTuneError(unavailable or "该系统不支持前端预览", 409)
    group = await db.get(DevGroup, project.group_id)
    if not group or not group.gitlab_base_url or not group.gitlab_token_enc:
        raise FineTuneError("研发组未配置 GitLab，无法启动预览")
    node = await _pick_runner(db, branch, offline_msg="人工调整所在 Runner 节点已离线，无法启动预览")

    # 并发上限（每 runner）
    max_conc = get_settings().preview_max_concurrent
    active_count = (
        await db.scalar(
            select(func.count(FineTunePreview.id)).where(
                FineTunePreview.runner_id == node.id,
                FineTunePreview.status.in_(("starting", "running")),
            )
        )
        or 0
    )
    existing = await db.scalar(
        select(FineTunePreview)
        .where(
            FineTunePreview.thread_id == thread.id,
            FineTunePreview.system_id == project.id,
            FineTunePreview.kind == kind,
        )
        .order_by(FineTunePreview.id.desc())
        .limit(1)
    )
    if existing and existing.status in ("starting", "running"):
        # 已在运行：重新签发 token 返回可用 URL（不重复起进程）
        token = sign_preview_token(
            me.id, thread.id, project.id, kind, web_origin=web_origin
        )
        existing.token_hash = preview_token_hash(token)
        existing.token_enc = encrypt(get_settings().secret_key, token)
        if existing.status == "running":
            existing.last_active_at = utcnow()
        await db.commit()
        return {
            **preview_to_out(existing, project.name),
            "url": build_preview_url(public_host, existing.public_port, token),
        }
    if existing and existing.status not in ("starting", "running") and active_count >= max_conc:
        raise FineTuneError(
            f"当前 Runner 上预览并发已达上限（{max_conc}），请先停止其他预览", 409
        )
    if existing is None and active_count >= max_conc:
        raise FineTuneError(
            f"当前 Runner 上预览并发已达上限（{max_conc}），请先停止其他预览", 409
        )
    public_port = await _allocate_public_port(db, exclude_id=existing.id if existing else None)
    token = sign_preview_token(me.id, thread.id, project.id, kind, web_origin=web_origin)
    token_hash = preview_token_hash(token)
    preview = existing or FineTunePreview(
        thread_id=thread.id, system_id=project.id, kind=kind, public_port=public_port
    )
    preview.public_port = public_port
    preview.status = "starting"
    preview.error = None
    preview.command = None
    preview.log_tail = None
    preview.internal_port = None
    preview.token_hash = token_hash
    preview.token_enc = encrypt(get_settings().secret_key, token)
    preview.runner_id = node.id
    # starting 超时兜底以 last_active_at 为起点（进度事件只刷新 updated_at，不会重置它）
    preview.last_active_at = utcnow()
    db.add(preview)
    await db.flush()
    git_token = decrypt(get_settings().secret_key, group.gitlab_token_enc)
    git_http_url = f"{group.gitlab_base_url.rstrip('/')}/{project.path}.git"
    existing_branch = branch.mr_iid is not None or branch.strategy == "reuse_open" or branch.last_sha is not None
    payload = {
        "preview_id": preview.id,
        "thread_id": thread.id,
        "system_id": project.id,
        "kind": kind,
        "branch": branch.branch,
        "base_branch": branch.base_branch,
        "base_sha": branch.last_sha or branch.base_sha,
        "existing_branch": existing_branch,
        "git_http_url": git_http_url,
        "default_branch": project.default_branch,
        "preview_config": project.preview_config or {},
        "sticky_runner_id": node.id,
    }
    task = await enqueue(
        db,
        type="preview_start",
        payload=payload,
        secrets={"git_token": git_token},
        requirement_id=req.id,
        status="queued",
        commit=False,
    )
    preview.runner_task_id = task.id
    await db.commit()
    _publish_ft(
        req.id,
        {"type": "ft_preview", "thread_id": thread.id, "preview": preview_to_out(preview, project.name)},
    )
    return {
        **preview_to_out(preview, project.name),
        "url": build_preview_url(public_host, public_port, token),
    }


async def stop_preview(
    db: AsyncSession,
    req: Requirement | None,
    thread: FineTuneThread,
    preview: FineTunePreview,
    *,
    stop_runner: bool = True,
) -> dict:
    was_active = preview.status in ("starting", "running")
    preview.status = "stopped"
    preview.token_hash = None
    preview.token_enc = None
    preview.internal_port = None
    preview.updated_at = utcnow()
    old_task = await db.get(RunnerTask, preview.runner_task_id) if preview.runner_task_id else None
    if old_task and old_task.status in ("queued", "claimed", "running"):
        # 未认领的直接取消；已认领的 runner 由 state 轮询感知并杀进程
        old_task.status = "cancelled"
        old_task.finished_at = utcnow()
    if was_active and stop_runner:
        project = await db.get(System, preview.system_id)
        group = await db.get(DevGroup, project.group_id) if project else None
        node_id = preview.runner_id
        if group and group.gitlab_base_url and node_id:
            token = decrypt(get_settings().secret_key, group.gitlab_token_enc) if group.gitlab_token_enc else None
            payload = {
                "preview_id": preview.id,
                "thread_id": preview.thread_id,
                "system_id": preview.system_id,
                "kind": preview.kind,
                "sticky_runner_id": node_id,
            }
            stop_task = await enqueue(
                db,
                type="preview_stop",
                payload=payload,
                secrets={"git_token": token} if token else None,
                requirement_id=req.id if req else None,
                status="queued",
                commit=False,
            )
            preview.runner_task_id = stop_task.id
        elif not node_id:
            preview.runner_task_id = None
    if req is not None:
        sys_name = None
        project = await db.get(System, preview.system_id)
        if project:
            sys_name = project.name
        _publish_ft(
            req.id,
            {"type": "ft_preview", "thread_id": preview.thread_id, "preview": preview_to_out(preview, sys_name)},
        )
    return preview_to_out(preview)


async def stop_preview_by_kind(
    db: AsyncSession, req: Requirement, thread: FineTuneThread, kind: str, system_id: int | None = None
) -> list[dict]:
    if kind != "frontend":
        raise FineTuneError("预览类型仅支持 frontend")
    stmt = select(FineTunePreview).where(
        FineTunePreview.thread_id == thread.id, FineTunePreview.kind == kind
    )
    if system_id:
        stmt = stmt.where(FineTunePreview.system_id == system_id)
    rows = (await db.scalars(stmt)).all()
    out = []
    for p in rows:
        if p.status != "stopped":
            out.append(await stop_preview(db, req, thread, p, stop_runner=True))
        else:
            out.append(preview_to_out(p))
    await db.commit()
    return out


async def preview_idle_sweep(db: AsyncSession) -> int:
    """空闲预览自动停止 + 卡死 starting 超时兜底（由调度器每分钟调用）。"""
    now = utcnow()
    idle_cutoff = now - timedelta(minutes=get_settings().preview_idle_minutes)
    starting_timeout_s = get_settings().preview_starting_timeout_s
    starting_cutoff = now - timedelta(seconds=starting_timeout_s)
    rows = (
        await db.scalars(
            select(FineTunePreview).where(
                FineTunePreview.status.in_(("starting", "running")),
            )
        )
    ).all()
    changed = 0
    for p in rows:
        last = _as_utc(p.last_active_at) or _as_utc(p.updated_at) or _as_utc(p.created_at)
        if p.status == "starting":
            # last_active_at 是启动时刻；进度事件只刷 updated_at，不会让卡死任务无限续命
            started = _as_utc(p.last_active_at) or _as_utc(p.created_at)
            if started and started < starting_cutoff:
                await _fail_stale_starting_preview(db, p, starting_timeout_s)
                changed += 1
            continue
        # running 空闲超时停止
        if last and last < idle_cutoff:
            thread = await db.get(FineTuneThread, p.thread_id)
            if thread:
                req = await db.get(Requirement, thread.requirement_id)
                await stop_preview(db, req, thread, p, stop_runner=True)
                changed += 1
    if changed:
        await db.commit()
    return changed


async def _fail_stale_starting_preview(
    db: AsyncSession, preview: FineTunePreview, timeout_s: int
) -> None:
    """starting 超时：落 failed + 可读 error，取消旧任务并补 stop 清理 runner 残留进程。"""
    old_task = await db.get(RunnerTask, preview.runner_task_id) if preview.runner_task_id else None
    if old_task and old_task.status in ("queued", "claimed", "running"):
        old_task.status = "cancelled"
        old_task.finished_at = utcnow()
    preview.status = "failed"
    preview.error = (
        f"预览启动超时（超过 {timeout_s}s 仍停在 starting）："
        "可能依赖安装或健康检查卡住，请查看日志后重试"
    )
    preview.internal_port = None
    preview.token_hash = None
    preview.token_enc = None
    preview.updated_at = utcnow()
    thread = await db.get(FineTuneThread, preview.thread_id)
    req = await db.get(Requirement, thread.requirement_id) if thread else None
    if preview.runner_id:
        try:
            stop_task = await enqueue(
                db,
                type="preview_stop",
                payload={
                    "preview_id": preview.id,
                    "thread_id": preview.thread_id,
                    "system_id": preview.system_id,
                    "kind": preview.kind,
                    "sticky_runner_id": preview.runner_id,
                },
                secrets=None,
                requirement_id=req.id if req else None,
                status="queued",
                commit=False,
            )
            preview.runner_task_id = stop_task.id
        except Exception:  # noqa: BLE001
            log.warning("stale preview stop enqueue failed", exc_info=True)
    if req is not None:
        project = await db.get(System, preview.system_id)
        _publish_ft(
            req.id,
            {
                "type": "ft_preview",
                "thread_id": preview.thread_id,
                "preview": preview_to_out(preview, project.name if project else None),
            },
        )


async def stop_all_previews_for_thread(
    db: AsyncSession, thread: FineTuneThread, req: Requirement | None = None
) -> list[dict]:
    rows = (
        await db.scalars(
            select(FineTunePreview).where(
                FineTunePreview.thread_id == thread.id,
                FineTunePreview.status.in_(("starting", "running")),
            )
        )
    ).all()
    out = []
    for p in rows:
        out.append(await stop_preview(db, req, thread, p, stop_runner=True))
    return out


async def touch_preview(db: AsyncSession, preview_id: int) -> None:
    p = await db.get(FineTunePreview, preview_id)
    if p:
        p.last_active_at = utcnow()
        await db.commit()


# ---------------------------------------------------------------------------
# 事件发布（复用 requirement 总线，带 ft_ 前缀 + thread_id）
# ---------------------------------------------------------------------------


def _publish_ft(req_id: int, event: dict) -> None:
    from .bus import bus

    bus.publish(req_id, {**event, "fine_tune": True})


async def append_events(
    db: AsyncSession, task: RunnerTask, events: list[dict], *, turn_id: int | None = None
) -> None:
    """fine_tune_turn 的任务事件：落 fine_tune_event + 直播 ft_raw/ft_text。"""
    from .routers.runner_api import _is_token_tick

    payload = task.payload or {}
    thread_id = payload.get("thread_id")
    job_id = payload.get("fine_tune_job_id")
    base = (
        await db.scalar(select(func.max(FineTuneEvent.seq)).where(FineTuneEvent.runner_task_id == task.id))
        or 0
    )
    for evt in events:
        if _is_token_tick(evt):
            continue
        kind = evt.get("kind")
        if kind in ("thinking", "tool_use", "tool_result", "usage") and not evt.get("parent"):
            stored = evt
        elif kind == "raw" and (evt.get("event") or {}).get("subtype") not in ("thinking_tokens", "init"):
            stored = evt.get("event") or {}
            stored["kind"] = "raw"
        else:
            stored = None
        if stored is not None:
            base += 1
            db.add(
                FineTuneEvent(
                    requirement_id=task.requirement_id,
                    thread_id=thread_id,
                    turn_id=turn_id or payload.get("turn_id"),
                    runner_task_id=task.id,
                    seq=base,
                    kind=str(kind)[:16],
                    payload=stored,
                )
            )
    for evt in events:
        kind = evt.get("kind")
        frame = {
            "fine_tune": True,
            "thread_id": thread_id,
            "job_id": job_id,
            "task_id": task.id,
        }
        if kind == "text_delta" and not evt.get("parent"):
            _publish_ft(
                task.requirement_id,
                {**frame, "type": "ft_text", "text": evt.get("text", "")},
            )
        elif kind == "text" and not evt.get("parent"):
            if not evt.get("streamed"):
                _publish_ft(
                    task.requirement_id,
                    {**frame, "type": "ft_text", "text": evt.get("text", "")},
                )
        elif kind == "raw":
            _publish_ft(
                task.requirement_id,
                {**frame, "type": "ft_raw", "event": evt.get("event", {})},
            )
        elif kind in ("thinking", "tool_use", "tool_result"):
            if kind == "thinking" and evt.get("streamed"):
                continue
            _publish_ft(task.requirement_id, {**frame, "type": "ft_raw", "event": evt})


# ---------------------------------------------------------------------------
# Runner 结果收尾
# ---------------------------------------------------------------------------


async def _reviewers_for(db: AsyncSession, group: DevGroup, project: System, creator: Person | None) -> list[str]:
    owners = await project_owners(db, project.id)
    reviewers = [u for u in [await gitlab_username_for(db, group, p) for p in owners] if u]
    if not reviewers and creator:
        uname = await gitlab_username_for(db, group, creator)
        if uname:
            reviewers = [uname]
    return reviewers


async def build_assistant_summary(
    db: AsyncSession, req: Requirement, thread: FineTuneThread, turn: FineTuneTurn
) -> str:
    jobs = (
        await db.scalars(select(FineTuneJob).where(FineTuneJob.turn_id == turn.id).order_by(FineTuneJob.id))
    ).all()
    names = {
        s.id: s.name
        for s in (
            await db.scalars(select(System).where(System.id.in_([j.system_id for j in jobs] or [0])))
        ).all()
    }
    parts = ["### 人工调整回合结果"]
    for j in jobs:
        name = names.get(j.system_id, f"系统 {j.system_id}")
        if j.status == "done":
            line = f"- **{name}**：已提交 `{j.commit_sha or '（无新提交）'}`"
            if j.mr_url:
                line += f"，MR !{j.mr_iid} {j.mr_url}"
            if j.changed_files:
                line += f"\n  改动文件：{', '.join(j.changed_files[:20])}" + ("…" if len(j.changed_files) > 20 else "")
            if j.test_summary:
                ts = j.test_summary
                ok = ts.get("ok")
                mark = "通过" if ok is True else ("失败" if ok is False else "未配置")
                line += f"\n  测试：{ts.get('cmd') or '（无 test_cmd）'}（{mark}）"
                if ts.get("summary"):
                    line += f" — {str(ts['summary'])[:300]}"
            if j.result_text:
                line += f"\n  {j.result_text[:1500]}"
            parts.append(line)
        elif j.status == "cancelled":
            parts.append(f"- **{name}**：已取消")
        else:
            parts.append(f"- **{name}**：失败 — {(j.error or '执行失败')[:500]}")
    return "\n".join(parts)


async def finish_fine_tune_job(
    db: AsyncSession,
    task: RunnerTask,
    *,
    status: str,
    data: dict,
    error: str | None = None,
) -> None:
    """runner 回调收尾：更新 job/branch、建/更新 Draft MR、回合汇总与通知。"""
    payload = task.payload or {}
    job_id = payload.get("fine_tune_job_id")
    job = await db.get(FineTuneJob, int(job_id)) if job_id else None
    if not job:
        # 兜底按 runner_task_id 查
        job = await db.scalar(select(FineTuneJob).where(FineTuneJob.runner_task_id == task.id))
    if not job:
        return
    if job.status == "cancelled" or task.status == "cancelled":
        return
    thread = await db.get(FineTuneThread, job.thread_id)
    req = await db.get(Requirement, thread.requirement_id) if thread else None
    project = await db.get(System, job.system_id)
    group = await db.get(DevGroup, project.group_id) if project else None
    branch = await db.scalar(
        select(FineTuneBranch).where(
            FineTuneBranch.thread_id == job.thread_id, FineTuneBranch.system_id == job.system_id
        )
    )
    if not req or not project or not group or not branch or not thread:
        job.status = "failed"
        job.error = "关联的人工调整线程/分支不存在"
        await db.commit()
        return

    if status == "done":
        job.status = "done"
        job.error = None
        job.result_text = str(data.get("text") or "")[:20000] or None
        pushed = data.get("status") == "pushed"
        if pushed:
            branch.branch = data.get("branch") or branch.branch
            # 推送成功即记录 commit/分支最新点：即使 MR 更新失败，下一轮也能基于已推分支继续
            job.commit_sha = data.get("commit_sha")
            if job.commit_sha:
                branch.last_sha = job.commit_sha
            if data.get("start_sha"):
                job.base_sha = data.get("start_sha")
            job.changed_files = data.get("changed_files") or []
            job.test_summary = data.get("test_summary")
            info = await finalize_job_mr(
                db, req, project, group, branch, job, data, thread=thread
            )
            if info.get("error"):
                job.status = "failed"
                job.error = info["error"]
            else:
                job.mr_iid = info.get("mr_iid")
                job.mr_url = info.get("mr_url")
                branch.mr_iid = info.get("mr_iid")
                branch.mr_url = info.get("mr_url")
                branch.mr_state = info.get("mr_state") or "open"
        else:
            # no_change 等：仍算完成，不建 MR
            job.changed_files = data.get("changed_files") or []
            job.test_summary = data.get("test_summary")
            if data.get("branch"):
                branch.branch = data["branch"]
        _publish_ft(
            req.id,
            {
                "type": "ft_job",
                "thread_id": thread.id,
                "turn_id": job.turn_id,
                "job": job_to_out(job, project.name),
            },
        )
    else:
        job.status = "failed"
        job.error = error or data.get("error") or "执行失败"
        _publish_ft(
            req.id,
            {
                "type": "ft_job",
                "thread_id": thread.id,
                "turn_id": job.turn_id,
                "job": job_to_out(job, project.name),
            },
        )

    # 回合是否全部终态
    jobs = (
        await db.scalars(select(FineTuneJob).where(FineTuneJob.turn_id == job.turn_id))
    ).all()
    if all(j.status in ("done", "failed", "cancelled") for j in jobs):
        turn = await db.get(FineTuneTurn, job.turn_id)
        if turn and turn.role == "user" and turn.status == "running":
            all_done = all(j.status == "done" for j in jobs)
            turn.status = "done" if all_done else "failed"
            errors = [j.error for j in jobs if j.status == "failed" and j.error]
            turn.error = "; ".join(errors)[:2000] if errors else None
            max_seq = (
                await db.scalar(
                    select(func.max(FineTuneTurn.seq)).where(FineTuneTurn.thread_id == thread.id)
                )
                or turn.seq
            )
            summary = await build_assistant_summary(db, req, thread, turn)
            msg = FineTuneTurn(
                thread_id=thread.id,
                seq=max_seq + 1,
                role="assistant",
                content=summary,
                status="done",
            )
            db.add(msg)
            await db.flush()
            _publish_ft(
                req.id,
                {
                    "type": "ft_turn_done",
                    "thread_id": thread.id,
                    "turn_id": turn.id,
                    "message": {
                        "id": msg.id,
                        "thread_id": thread.id,
                        "seq": msg.seq,
                        "role": "assistant",
                        "content": msg.content,
                        "status": "done",
                        "jobs": [
                            job_to_out(j, project.name if j.system_id == project.id else None)
                            for j in jobs
                        ],
                        "created_at": iso(msg.created_at),
                    },
                    "turn_status": turn.status,
                    "error": turn.error,
                },
            )
            creator = await db.get(Person, thread.created_by)
            try:
                brief = f"🔧 人工调整回合完成：需求 {req.code}《{req.title}》"
                if turn.status == "failed":
                    brief += f"（部分失败：{(turn.error or '')[:160]}）"
                else:
                    mrs = [f"!{j.mr_iid}" for j in jobs if j.mr_iid]
                    if mrs:
                        brief += f"，MR {' '.join(mrs)}（Draft）"
                await notify(db, group, brief, reason="fine_tune_turn", mention=merge_mentions(creator))
            except Exception:  # noqa: BLE001 通知失败不吞回合结果
                log.warning("fine_tune notify failed for thread %s", thread.id, exc_info=True)
    await db.commit()


async def finalize_job_mr(
    db: AsyncSession,
    req: Requirement,
    project: System,
    group: DevGroup,
    branch: FineTuneBranch,
    job: FineTuneJob,
    data: dict,
    *,
    thread: FineTuneThread,
) -> dict:
    """runner 推送后创建/更新 MR：Draft + vega-fine-tune 标签 + 目标分支快照，幂等复用。"""
    gl = _gitlab_client(group)
    if gl is None:
        return {"error": "研发组 GitLab 配置缺失，无法创建/更新 MR（分支已推送）"}
    source = data.get("branch") or branch.branch
    target = branch.base_branch or mr_target_branch(req, project)
    commit_sha = data.get("commit_sha") or ""
    creator = await db.get(Person, thread.created_by)
    reviewers = await _reviewers_for(db, group, project, creator)
    title_base = f"[人工调整] {req.code}：{req.title}"
    try:
        async with client_ctx() as client:
            mr: dict | None = None
            if branch.mr_iid:
                try:
                    detail = await gl.mr_detail(client, project.gitlab_project_id, branch.mr_iid)
                except Exception:  # noqa: BLE001 查不到按新建走
                    detail = None
                if detail and detail.get("state") == "opened":
                    mr = detail
            if mr is None:
                mr = await gl.find_open_mr(client, project.gitlab_project_id, source_branch=source)
            if mr is None:
                mr = await gl.create_mr(
                    client,
                    project.gitlab_project_id,
                    source=source,
                    target=target,
                    title=_draft_title(title_base),
                    description=(
                        f"人工调整（线程 #{thread.id}，回合 #{job.turn_id}）基于需求 {req.code}《{req.title}》的上一轮结果增量修改。\n\n"
                        f"- 分支：`{source}` → `{target}`\n"
                        f"- 提交：`{commit_sha}`\n"
                        "- 人工调整进行中，MR 保持 Draft 并带 `vega-fine-tune` 标签；点「完成人工调整」后交回现有 MR 流程。\n\n"
                        "🤖 Generated with 经纬AI研发交付平台"
                    ),
                    assignee_usernames=reviewers,
                    labels=f"ai-gen,{FINE_TUNE_LABEL}",
                )
            # 已存在 open MR（原开发 MR 或复用微调 MR）：确保 Draft + 标签
            title = _draft_title(mr.get("title") or title_base)
            labels = _normalize_labels(mr.get("labels"))
            if FINE_TUNE_LABEL not in labels:
                labels.append(FINE_TUNE_LABEL)
            if (
                mr.get("title") != title
                or _normalize_labels(mr.get("labels")) != labels
                or mr.get("target_branch") != target
            ):
                try:
                    mr = await gl.update_mr(
                        client,
                        project.gitlab_project_id,
                        mr["iid"],
                        title=title,
                        labels=",".join(labels),
                        target_branch=target,
                    )
                except Exception:  # noqa: BLE001 标签更新失败不阻断回合结果
                    log.warning("更新微调 MR !%s 失败", mr.get("iid"), exc_info=True)
            return {
                "commit_sha": commit_sha,
                "mr_iid": mr.get("iid"),
                "mr_url": mr.get("web_url"),
                "mr_state": "open",
            }
    except Exception as e:  # noqa: BLE001
        err = str(e) or e.__class__.__name__
        log.warning("fine_tune MR create/update failed thread=%s job=%s: %s", thread.id, job.id, err)
        return {"error": f"MR 创建/更新失败：{err}"}


async def apply_preview_progress(db: AsyncSession, task: RunnerTask, events: list[dict]) -> None:
    """runner 预览启动阶段进度（prepare/install/start）：刷新 command/log_tail 并推 SSE。"""
    payload = task.payload or {}
    preview_id = payload.get("preview_id")
    preview = await db.get(FineTunePreview, int(preview_id)) if preview_id else None
    if not preview or preview.status != "starting":
        return
    changed = False
    for evt in events or []:
        if not isinstance(evt, dict) or evt.get("kind") != "preview_progress":
            continue
        if evt.get("command"):
            preview.command = str(evt["command"])
        if "log_tail" in evt:
            preview.log_tail = str(evt.get("log_tail") or "")
        changed = True
    if not changed:
        return
    preview.updated_at = utcnow()
    project = await db.get(System, preview.system_id)
    if task.requirement_id:
        _publish_ft(
            task.requirement_id,
            {
                "type": "ft_preview",
                "thread_id": preview.thread_id,
                "preview": preview_to_out(preview, project.name if project else None),
            },
        )


async def finish_preview_task(
    db: AsyncSession, task: RunnerTask, *, status: str, data: dict, error: str | None = None
) -> None:
    payload = task.payload or {}
    preview_id = payload.get("preview_id")
    preview = await db.get(FineTunePreview, int(preview_id)) if preview_id else None
    if not preview:
        return
    if preview.runner_task_id and preview.runner_task_id != task.id:
        # 旧任务结果（已被超时清扫或新的启动/停止任务取代）不覆盖当前状态
        return
    if task.status == "cancelled":
        if task.type == "preview_start" and preview.status != "failed":
            preview.status = "stopped"
            await _enqueue_compensating_stop(db, preview, task)
        return
    if preview.status == "stopped" and task.type == "preview_start":
        # 启动任务还在途时用户已点停止：补发 stop 兜底，避免 runner 残留进程
        await _enqueue_compensating_stop(db, preview, task)
        return
    if task.type == "preview_start":
        if status == "done" and data.get("status") == "running":
            preview.status = "running"
            preview.internal_port = data.get("internal_port")
            preview.command = data.get("command")
            preview.error = None
            preview.log_tail = data.get("log_tail")
            preview.last_active_at = utcnow()
        else:
            preview.status = "failed"
            preview.error = error or data.get("error") or "预览启动失败"
            preview.log_tail = data.get("log_tail") or preview.log_tail
            preview.command = data.get("command") or preview.command
            preview.internal_port = None
            preview.token_hash = None
            preview.token_enc = None
    elif task.type == "preview_stop":
        if preview.status != "failed":
            preview.status = "stopped"
            preview.error = None
        preview.internal_port = None
        preview.token_hash = None
        preview.token_enc = None
    project = await db.get(System, preview.system_id)
    if task.requirement_id:
        _publish_ft(
            task.requirement_id,
            {
                "type": "ft_preview",
                "thread_id": preview.thread_id,
                "preview": preview_to_out(preview, project.name if project else None),
            },
        )
    await db.commit()


async def _enqueue_compensating_stop(
    db: AsyncSession, preview: FineTunePreview, start_task: RunnerTask
) -> None:
    """停止请求到达时 start 仍在途：补一条 preview_stop 让 runner 清理已起进程。"""
    try:
        task = await enqueue(
            db,
            type="preview_stop",
            payload={
                "preview_id": preview.id,
                "thread_id": preview.thread_id,
                "system_id": preview.system_id,
                "kind": preview.kind,
                "sticky_runner_id": start_task.runner_id,
            },
            secrets=None,
            requirement_id=start_task.requirement_id,
            status="queued",
            commit=False,
        )
        preview.runner_task_id = task.id
    except Exception:  # noqa: BLE001
        log.warning("compensating preview_stop enqueue failed", exc_info=True)
