"""GitLab webhook 接收：全局单一地址 /webhooks/gitlab。

组识别靠 X-Gitlab-Token 与各组 webhook_secret 比对（单一地址没有 group_id 路径段）。
事件路由（13.12 语义）：
- Push Hook → 只落库，不播报（提交统计由定时任务扫描）
- Merge Request Hook → update（新推送）若命中项目 audit_prefixes → 入队 AI 初审；
  merge / close 动作当场收尾任务并播报（13.12 有时不发 merge，merge_poll 轮询兜底）
- Pipeline Hook → success 静默；若 builds 中有成功的 Deploy 阶段 job 则落 deploy_event；
  failed → 后台 LLM 根因分析 → @提交人
- Deployment Hook → success 落 deploy_event（去重）→ 后台匹配待测需求并触发 QA 测试
"""

from __future__ import annotations

import datetime
import logging
import re

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import get_settings
from ..crypto import decrypt
from ..db import get_db, sessionmaker
from ..gitlab import client_ctx
from ..jobs import (
    MR_CLOSED_MARK,
    _gitlab,
    _notify_task_final,
    ci_failure_analysis,
    notify_review_mismatch,
    review_head_mismatch,
)
from ..terminal import mark_requirement_terminal
from ..llm import am_user_key, build_claude_env, resolve_llm
from ..notify import merge_mentions, notify, project_owners
from ..bug_feedback import deploy_allowed_refs
from ..models import (
    DeployEvent,
    DevGroup,
    DevTask,
    GitlabEvent,
    MrReview,
    Person,
    Requirement,
    System,
    utcnow,
)
from ..person_links import gitlab_username_for, person_by_gitlab
from ..queue import enqueue

log = logging.getLogger(__name__)
router = APIRouter(prefix="/webhooks/gitlab", tags=["webhooks"])





def _task_in_project(project_id: int):
    """任务按所属仓匹配；加列前的旧任务（system_id 为空）回落到需求主仓。"""
    return or_(
        DevTask.system_id == project_id,
        and_(DevTask.system_id.is_(None), Requirement.system_id == project_id),
    )


def _project_id(payload: dict) -> int | None:
    """MR / Pipeline hook 没有顶层 project_id：项目 id 在 project.id（13.12 实测）。
    只认顶层会让项目查不到 → MR 播报显示「?」，AI 初审也永远不入队。"""
    return payload.get("project_id") or (payload.get("project") or {}).get("id")


@router.post("")
async def gitlab_webhook(
    request: Request,
    background: BackgroundTasks,
    x_gitlab_event: str = Header(default=""),
    x_gitlab_token: str = Header(default=""),
    db: AsyncSession = Depends(get_db),
) -> dict:
    group = await db.scalar(select(DevGroup).where(DevGroup.webhook_secret == x_gitlab_token))
    if not group or not x_gitlab_token:
        raise HTTPException(403, "webhook token 校验失败")

    payload = await request.json()
    event = GitlabEvent(group_id=group.id, event_type=x_gitlab_event, payload=payload)
    db.add(event)
    # 后台任务按 event.id 回查并标记 handled；add 不会分配主键，必须先 flush
    await db.flush()

    try:
        if x_gitlab_event == "Push Hook":
            pass  # 推送不再播报；事件已落库，提交统计由 collect_day 扫描
        elif x_gitlab_event == "Merge Request Hook":
            await _on_mr(db, group, payload, background)
        elif x_gitlab_event == "Pipeline Hook":
            await _on_pipeline(db, group, payload, background, event.id)
        elif x_gitlab_event == "Deployment Hook":
            await _on_deployment(db, group, payload, background)
    except Exception:  # noqa: BLE001 事件处理失败不影响 200 返回（GitLab 会重试打爆）
        log.exception("webhook handler failed: %s", x_gitlab_event)

    await db.commit()
    return {"ok": True}


async def _on_mr(db: AsyncSession, group: DevGroup, payload: dict, background: BackgroundTasks) -> None:
    attrs = payload.get("object_attributes") or {}
    action = attrs.get("action")
    if action in ("merge", "close"):
        # 人工在 GitLab 关闭/合并 MR：当场收尾并播报。只靠 merge_poll 兜底时，
        # 任务创建人和项目负责人最多要等 10 分钟，且 close 事件过去完全没处理。
        event_id = await _mark_task_final(
            db,
            group,
            _project_id(payload),
            attrs.get("iid"),
            merged=action == "merge",
            sha=(attrs.get("last_commit") or {}).get("id"),
            merge_sha=attrs.get("merge_commit_sha") or attrs.get("squash_commit_sha"),
        )
        if event_id:
            async def _run_virtual() -> None:
                from ..deploy import handle_deploy_event

                async with sessionmaker()() as s:
                    try:
                        await handle_deploy_event(s, event_id)
                    except Exception:  # noqa: BLE001 失败时 handled_at 留空，兜底轮询会重试
                        log.exception("deploy event handling failed: %s", event_id)

            background.add_task(_run_virtual)
    if action in ("open", "reopen", "update"):
        _maybe_enqueue_mr_review(background, group.id, _project_id(payload), payload)


def _maybe_enqueue_mr_review(background: BackgroundTasks, group_id: int, gitlab_project_id, payload: dict) -> None:
    """项目配了 audit_prefixes 才审（fail-closed）；实际判定放后台，不阻塞 webhook 响应。"""
    background.add_task(_enqueue_mr_review_if_needed, group_id, gitlab_project_id, payload)


_SKIP_REVIEW_ERROR = "MR 无可审变更（0 文件差异或目标分支异常），跳过 AI 初审"


async def _enqueue_mr_review_if_needed(group_id: int, gitlab_project_id, payload: dict) -> str | None:
    """入队 AI 初审；返回跳过原因字符串（None 表示已入队），供 backfill 记录日志。"""
    try:
        async with sessionmaker()() as s:
            group = await s.get(DevGroup, group_id)
            project = await s.scalar(
                select(System).where(
                    System.group_id == group_id, System.gitlab_project_id == gitlab_project_id
                )
            )
            if not group or not project:
                return "group_or_project_missing"
            if not project.audit_prefixes:
                return "no_audit_prefixes"
            gl = _gitlab(group)
            if not gl:
                return "no_gitlab"
            attrs = payload.get("object_attributes") or {}
            iid = attrs.get("iid")
            if not iid:
                return "missing_mr_iid"
            sha = (attrs.get("last_commit") or {}).get("id") or ""
            async with client_ctx() as client:
                changes = await gl.mr_changes(client, project.gitlab_project_id, iid)
                detail = await gl.mr_detail(client, project.gitlab_project_id, iid)
            from ..fine_tune import active_thread_for_mr, has_active_fine_tune, mr_labels_include_fine_tune

            # 微调 MR（Draft + vega-fine-tune 标签）或需求处于活跃微调会话：暂停自动初审
            if mr_labels_include_fine_tune(detail) or str(detail.get("title") or "").lower().startswith("draft:"):
                return "fine_tune_draft"
            if await active_thread_for_mr(s, project.id, iid):
                return "fine_tune_active"
            task_row = await s.scalar(
                select(DevTask.requirement_id)
                .join(Requirement, DevTask.requirement_id == Requirement.id)
                .where(
                    DevTask.mr_iid == iid,
                    or_(
                        DevTask.system_id == project.id,
                        and_(DevTask.system_id.is_(None), Requirement.system_id == project.id),
                    ),
                )
                .order_by(DevTask.id.desc())
                .limit(1)
            )
            if task_row and await has_active_fine_tune(s, task_row):
                return "fine_tune_active"
            # MR hook 的顶层没有 author 字段（只有 user / object_attributes），
            # 外部 MR 要按「MR 作者」匹配人员，只能取详情里的 author.username；
            # 取不到就落回研发组 → proxy 默认，评审会用错模型甚至打不出去
            author = ((detail.get("author") or {}).get("username")) or (
                (payload.get("author") or {}).get("username")
            )
            # MR 详情里的 head sha 才是当前真实头；事件里 last_commit 可能是 close/reopen
            # 之前的旧头（分支被强推/删建后已不可达），优先用详情值
            sha = detail.get("sha") or sha or ""
            if not sha:
                return "missing_head_sha"
            # 熔断：同一 MR 24h 内最多审 5 次，高频推分支不再持续烧初审 token
            # （列是 timestamptz：PG 侧 asyncpg 要求 aware，SQLite 落库时会丢掉 tz，两种库都可比）
            day_ago = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=24)
            n_recent = len(
                (
                    await s.scalars(
                        select(MrReview.id).where(
                            MrReview.system_id == project.id,
                            MrReview.mr_iid == iid,
                            MrReview.created_at >= day_ago,
                        )
                    )
                ).all()
            )
            if n_recent >= 5:
                log.warning("mr !%s 初审熔断：24h 内已审 %d 次", iid, n_recent)
                return "circuit_breaker"
            hits = [
                c["new_path"]
                for c in changes
                if c.get("new_path") and any(c["new_path"].startswith(p) for p in project.audit_prefixes)
            ]
            if not hits:
                if changes:
                    # 变更文件不在审计前缀范围内：静默跳过，不建记录、不通知
                    return "no_matching_audit_prefix"
                # 空 MR / 目标分支异常：留痕为 failed 并通知一次负责人，不再静默丢弃
                existing = await s.scalar(
                    select(MrReview).where(
                        MrReview.system_id == project.id,
                        MrReview.mr_iid == iid,
                        MrReview.head_sha == sha,
                    )
                )
                if existing:
                    if existing.verdict != "failed":
                        # 同 sha 已有有效结论（如 approve）：不被后续空变更事件覆盖
                        log.info(
                            "mr !%s sha=%s 已有结论 %s，空变更事件不覆盖",
                            iid,
                            sha[:8],
                            existing.verdict,
                        )
                        return "no_reviewable_changes"
                    existing.verdict, existing.error = "failed", _SKIP_REVIEW_ERROR
                    await s.commit()
                    log.info(
                        "mr !%s sha=%s 无可审变更，已有同 sha 记录，不重复通知",
                        iid,
                        sha[:8],
                    )
                    return "no_reviewable_changes"
                s.add(
                    MrReview(
                        system_id=project.id,
                        group_id=group.id,
                        mr_iid=iid,
                        head_sha=sha,
                        title=str(attrs.get("title") or "")[:256],
                        source_branch=attrs.get("source_branch"),
                        target_branch=attrs.get("target_branch"),
                        changed_files=hits,
                        verdict="failed",
                        error=_SKIP_REVIEW_ERROR,
                    )
                )
                try:
                    await s.commit()
                except IntegrityError:
                    return "no_reviewable_changes"
                row = (
                    await s.execute(
                        select(DevTask, Requirement, Person)
                        .join(Requirement, DevTask.requirement_id == Requirement.id)
                        .join(Person, DevTask.creator_id == Person.id)
                        .where(_task_in_project(project.id), DevTask.mr_iid == iid)
                    )
                ).first()
                reviewer = row.Person if row else None
                if not reviewer and author:
                    reviewer = await person_by_gitlab(s, group, username=author)
                owners = await project_owners(s, project.id)
                text = (
                    f"⚠️ MR 跳过 AI 初审：{project.path} !{iid}\n{_SKIP_REVIEW_ERROR}"
                )
                if row:
                    text += (
                        f"\n任务 {row.DevTask.code} · 需求 {row.Requirement.code}"
                        f"《{row.Requirement.title}》{row.DevTask.mr_url or ''}"
                    )
                await notify(
                    s,
                    group,
                    text,
                    reason="mr_review_skipped",
                    mention=merge_mentions(reviewer, *owners),
                )
                return "no_reviewable_changes"
            # 一行 = 一个 (project, iid, sha)：在审/已审不重复入队（并发事件靠唯一约束挡）；
            # 失败可重试——runner 偶发挂（LLM 抖动、claude 退出）不该让这个 commit 永远没人审
            existing = await s.scalar(
                select(MrReview).where(
                    MrReview.system_id == project.id,
                    MrReview.mr_iid == iid,
                    MrReview.head_sha == sha,
                )
            )
            if existing:
                if existing.verdict != "failed":
                    return "already_reviewed"
                existing.verdict, existing.error, existing.summary = "pending", None, None
                existing.issues, existing.gate, existing.flow_state = [], "", ""
                existing.changed_files = hits
            else:
                # 入队即建占位行：(project, iid, sha) 唯一约束挡住并发事件重复入队
                s.add(
                    MrReview(
                        system_id=project.id,
                        group_id=group.id,
                        mr_iid=iid,
                        head_sha=sha,
                        title=str(attrs.get("title") or "")[:256],
                        source_branch=attrs.get("source_branch"),
                        target_branch=attrs.get("target_branch"),
                        changed_files=hits,
                        verdict="pending",
                    )
                )
            try:
                await s.commit()
            except IntegrityError:
                return "duplicate_enqueued"
            # 评审用的 proxy user_key 必须落到一个有 key 的人：平台公共 key 可为空，
            # 空 key 会被代理拒绝（claude 侧表现为 unrecognized_model）。
            row = (
                await s.execute(
                    select(DevTask, Requirement, Person)
                    .join(Requirement, DevTask.requirement_id == Requirement.id)
                    .join(Person, DevTask.creator_id == Person.id)
                    .where(_task_in_project(project.id), DevTask.mr_iid == iid)
                )
            ).first()
            reviewer = row.Person if row else None
            if not reviewer and author:
                reviewer = await person_by_gitlab(s, group, username=author)
            token = decrypt(get_settings().secret_key, group.gitlab_token_enc)
            # 评审也是「这个人提的改动」，用本人配置的模型（p-url/p-api-key 随请求下发）；
            # 外部 MR 匹配不到人时 reviewer 为空，自然落到研发组 → proxy 默认
            target = resolve_llm(reviewer, group)
            # 项目级 team/agent 绑定直选注入团队资产；稳定 conv-id 让 proxy 的
            # 「是否关联资产」提问至多发生在该 MR 的首次评审
            env = build_claude_env(
                target,
                team_id=project.am_team_id or group.am_team_id,
                agent_id=project.am_agent_id,
                user_key=am_user_key(reviewer),
                conversation_id=f"vega-mr-{project.id}-{iid}",
            )
            await enqueue(
                s,
                type="mr_review",
                payload={
                    "system_id": project.id,
                    "mr": {
                        "iid": iid,
                        "title": attrs.get("title") or "",
                        "sha": sha,
                        "source_branch": attrs.get("source_branch"),
                        "target_branch": attrs.get("target_branch"),
                        "author": (payload.get("author") or {}).get("name", ""),
                    },
                    "git_http_url": f"{group.gitlab_base_url.rstrip('/')}/{project.path}.git",
                    "default_branch": project.default_branch,
                    "changed_files": hits,
                },
                secrets={"git_token": token, "claude_env": env},
                # 平台 MR 关联到开发任务：评审 modify 时据此触发方案返工；外部 MR 无任务则留空
                requirement_id=row.DevTask.requirement_id if row else None,
                dev_task_id=row.DevTask.id if row else None,
            )
    except Exception:  # noqa: BLE001 初审入队失败不影响 webhook；下个 update 事件还会再试
        log.exception("enqueue mr_review failed")
        return "error"


async def _on_pipeline(
    db: AsyncSession, group: DevGroup, payload: dict, background: BackgroundTasks, event_id: int
) -> None:
    attrs = payload.get("object_attributes") or {}
    status = attrs.get("status")
    project = await db.scalar(
        select(System).where(
            System.group_id == group.id, System.gitlab_project_id == _project_id(payload)
        )
    )
    if status == "success":
        # 成功静默（设计要求），只更新关联任务状态
        await _mark_task_cicd_ok(db, attrs.get("ref"))
        # 部分共享 CI 模板不声明 environment，GitLab 不发 Deployment Hook；
        # 用自己的 Deploy 阶段 job 成功作为部署信号（与 Deployment Hook 共用去重）。
        signal = _pipeline_deploy_signal(payload)
        if signal and project:
            environment, ref, sha, build = signal
            deploy_payload = {
                "source": "pipeline_hook",
                "pipeline": {
                    "id": attrs.get("id"),
                    "ref": ref,
                    "sha": sha,
                    "status": status,
                },
                "build": {
                    "id": build.get("id"),
                    "name": build.get("name"),
                    "stage": build.get("stage"),
                    "status": build.get("status"),
                    "environment": build.get("environment"),
                    "web_url": build.get("web_url"),
                },
            }
            try:
                event_id = await _store_deploy_event(
                    db, project, environment, ref, sha, deploy_payload
                )
            except IntegrityError:
                await db.rollback()
                return
            if event_id is not None:
                async def _run_deploy() -> None:
                    from ..deploy import handle_deploy_event

                    async with sessionmaker()() as s:
                        try:
                            await handle_deploy_event(s, event_id)
                        except Exception:  # noqa: BLE001 失败时 handled_at 留空，兜底轮询会重试
                            log.exception("deploy event handling failed: %s", event_id)

                background.add_task(_run_deploy)
        return
    if status != "failed" or not project:
        return
    # LLM 分析放后台，不阻塞 webhook 响应
    async def _run() -> None:
        async with sessionmaker()() as s:
            g = await s.get(DevGroup, group.id)
            p = await s.get(System, project.id)
            await ci_failure_analysis(s, g, p, payload)
            ev = await s.get(GitlabEvent, event_id)
            if ev:
                ev.handled_at = utcnow()
                await s.commit()

    background.add_task(_run)


def _env_name(value: object) -> str:
    """GitLab environment 字段兼容字符串与 {\"name\": ...} 两种形态。"""
    if isinstance(value, dict):
        value = value.get("name")
    return str(value or "").strip()


def _pipeline_deploy_signal(payload: dict) -> tuple[str, str, str, dict] | None:
    """Pipeline Hook 里存在成功的 Deploy 阶段 job 时返回 (environment, ref, sha, build)。

    Deploy job 未声明 environment 时以 pipeline ref（去掉 refs/heads/）作为环境名，
    这样 deploy_env_map 可按分支名（如 nightly）配置映射。
    """
    attrs = payload.get("object_attributes") or {}
    if attrs.get("status") != "success":
        return None
    build = next(
        (
            b
            for b in (payload.get("builds") or [])
            if isinstance(b, dict)
            and str(b.get("stage") or "").strip().lower() == "deploy"
            and b.get("status") == "success"
        ),
        None,
    )
    if not build:
        return None
    sha = str(attrs.get("sha") or "").strip()
    ref = str(attrs.get("ref") or "").strip().removeprefix("refs/heads/")
    if not sha or not ref:
        return None
    environment = _env_name(build.get("environment")) or _env_name(payload.get("environment")) or ref
    return environment, ref, sha, build


_COMMIT_URL_SHA = re.compile(r"/commit/([0-9a-fA-F]{7,40})(?=[/?#]|$)")


def _deploy_sha(payload: dict, deployable: dict) -> str:
    """部署提交 sha：deployable/payload 字段 → commit_url 完整 sha → short_sha。"""
    sha = deployable.get("sha") or payload.get("sha") or ""
    if sha:
        return str(sha).strip()
    m = _COMMIT_URL_SHA.search(str(payload.get("commit_url") or ""))
    if m:
        return m.group(1)
    return str(payload.get("short_sha") or "").strip()


def _same_sha(a: str, b: str) -> bool:
    if not a or not b:
        return False
    return a == b or a.startswith(b) or b.startswith(a)


def _pick_allowed_ref(candidates: list[str], allowed: list[str]) -> str:
    if not allowed:
        return candidates[0] if candidates else ""
    return next((r for r in candidates if r in allowed), "")


async def _resolve_deploy_ref(
    db: AsyncSession, group: DevGroup, project: System, environment: str, sha: str
) -> str:
    """从 GitLab 反查部署分支：先查同环境同 sha 的成功部署，再查提交所在分支。"""
    gl = _gitlab(group)
    if not gl:
        return ""
    allowed = await deploy_allowed_refs(db, project)
    candidates: list[str] = []
    try:
        async with client_ctx() as client:
            try:
                rows = await gl.list_deployments(
                    client, project.gitlab_project_id, environment=environment
                )
            except httpx.HTTPError:
                rows = []
            for row in rows:
                row_env = str((row.get("environment") or {}).get("name") or "").strip()
                if row_env and row_env != environment:
                    continue
                row_deployable = row.get("deployable") or {}
                row_sha = str(row.get("sha") or row_deployable.get("sha") or "")
                if row.get("status") != "success" or not _same_sha(row_sha, sha):
                    continue
                ref = str(row.get("ref") or row_deployable.get("ref") or "").removeprefix(
                    "refs/heads/"
                )
                if ref and ref not in candidates:
                    candidates.append(ref)
            picked = _pick_allowed_ref(candidates, allowed)
            if picked:
                return picked
            try:
                refs = await gl.commit_branches(client, project.gitlab_project_id, sha)
            except httpx.HTTPError:
                refs = []
            for row in refs:
                if row.get("type", "branch") != "branch":
                    continue
                ref = str(row.get("name") or "").removeprefix("refs/heads/")
                if ref and ref not in candidates:
                    candidates.append(ref)
            return _pick_allowed_ref(candidates, allowed)
    except Exception:  # noqa: BLE001 GitLab 不可用：解析不到就跳过，不放宽分支校验
        log.exception("resolve deploy ref failed: project=%s sha=%s", project.gitlab_project_id, sha)
        return ""


async def _store_deploy_event(
    db: AsyncSession,
    project: System,
    environment: str,
    ref: str,
    sha: str,
    payload: dict,
) -> int | None:
    """校验分支并落去重 DeployEvent；分支不允许或已存在返回 None。"""
    allowed = await deploy_allowed_refs(db, project)
    if allowed and ref not in allowed:
        return None
    exists = await db.scalar(
        select(DeployEvent.id).where(
            DeployEvent.system_id == project.id,
            DeployEvent.environment == environment,
            DeployEvent.sha == sha,
        )
    )
    if exists:
        return None
    ev = DeployEvent(
        system_id=project.id,
        gitlab_project_id=project.gitlab_project_id,
        environment=environment,
        ref=ref or None,
        sha=sha,
        status="success",
        deployed_at=utcnow(),
        payload=payload,
    )
    db.add(ev)
    await db.flush()
    return ev.id


async def _on_deployment(
    db: AsyncSession, group: DevGroup, payload: dict, background: BackgroundTasks
) -> None:
    """部署成功 → 落 deploy_event → 后台匹配待测需求并触发 QA 测试。

    13.12 的 Deployment Hook 有时不带 deployable/ref/sha（只有 commit_url + short_sha）：
    sha 从 commit_url/short_sha 兜底；ref 缺失时在后台调 GitLab API 反查，不阻塞响应。
    只认 success、且 ref 在系统配置的分支里；重复事件由唯一键挡住。
    """
    if payload.get("status") != "success":
        return
    project = await db.scalar(
        select(System).where(
            System.group_id == group.id, System.gitlab_project_id == _project_id(payload)
        )
    )
    if not project:
        return
    deployable = payload.get("deployable") or {}
    environment = (payload.get("environment") or "").strip()
    sha = _deploy_sha(payload, deployable)
    if not environment or not sha:
        return
    ref = (deployable.get("ref") or payload.get("ref") or "").removeprefix("refs/heads/")
    if not ref:
        group_id, project_id = group.id, project.id

        async def _resolve_and_store() -> None:
            from ..deploy import handle_deploy_event

            async with sessionmaker()() as s:
                g = await s.get(DevGroup, group_id)
                p = await s.get(System, project_id)
                if not g or not p:
                    return
                resolved = await _resolve_deploy_ref(s, g, p, environment, sha)
                if not resolved:
                    return
                try:
                    event_id = await _store_deploy_event(s, p, environment, resolved, sha, payload)
                except IntegrityError:
                    await s.rollback()
                    return
                if event_id is None:
                    return
                await s.commit()
                try:
                    await handle_deploy_event(s, event_id)
                except Exception:  # noqa: BLE001 失败时 handled_at 留空，兜底轮询会重试
                    log.exception("deploy event handling failed: %s", event_id)

        background.add_task(_resolve_and_store)
        return
    event_id = await _store_deploy_event(db, project, environment, ref, sha, payload)
    if event_id is None:
        return

    async def _run() -> None:
        from ..deploy import handle_deploy_event

        async with sessionmaker()() as s:
            try:
                await handle_deploy_event(s, event_id)
            except Exception:  # noqa: BLE001 失败时 handled_at 留空，兜底轮询会重试
                log.exception("deploy event handling failed: %s", event_id)

    background.add_task(_run)


async def _mark_task_final(
    db: AsyncSession,
    group: DevGroup,
    gitlab_project_id: int | None,
    mr_iid: int | None,
    *,
    merged: bool,
    sha: str | None = None,
    merge_sha: str | None = None,
) -> int | None:
    """MR 关了/合了：按「项目 + MR iid」找到任务收尾，并立刻播报（与 merge_poll 同文案）。

    iid 只在项目内唯一，必须连项目一起匹配；任务已 done 说明轮询/另一个事件已经处理过，
    直接返回，避免重复通知。返回新生成的虚拟部署事件 id（调用方后台处理）。"""
    if not mr_iid or not gitlab_project_id:
        return None
    project = await db.scalar(
        select(System).where(
            System.group_id == group.id, System.gitlab_project_id == gitlab_project_id
        )
    )
    if not project:
        return None
    row = (
        await db.execute(
            select(DevTask, Requirement)
            .join(Requirement, DevTask.requirement_id == Requirement.id)
            .where(_task_in_project(project.id), DevTask.mr_iid == mr_iid)
        )
    ).first()
    if not row:
        return None
    task, req = row
    from ..fine_tune import has_active_fine_tune

    if await has_active_fine_tune(db, req.id):
        # 活跃微调会话期间不自动收尾（微调下一轮会检测到 MR 合并并切新分支）
        return None
    if task.status == "done":
        return None
    task.status = "done"
    event_id = None
    if merged:
        task.merged_at = utcnow()
        from ..deploy import create_virtual_deploy

        event_id = await create_virtual_deploy(
            db,
            task,
            project,
            merged_at=task.merged_at,
            merge_sha=str(merge_sha) if merge_sha else None,
        )
        await mark_requirement_terminal(db, req.id)
        if approved := await review_head_mismatch(db, project.id, mr_iid, sha):
            await notify_review_mismatch(db, group, req, task, approved, sha)
        await _notify_task_final(db, group, req, task, "merged")
    else:
        task.error = task.error or MR_CLOSED_MARK
        await _notify_task_final(db, group, req, task, "closed")
    return event_id


async def _mark_task_cicd_ok(db: AsyncSession, ref: str | None) -> None:
    if not ref:
        return
    task = await db.scalar(select(DevTask).where(DevTask.branch == ref.removeprefix("refs/heads/")))
    if task and task.status == "cicd":
        task.status = "reviewing"
