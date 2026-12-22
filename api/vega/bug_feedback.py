"""Bug 反馈与修复流程的共享逻辑：迭代分支快照、分支覆盖口径、部署分支白名单。

Bug 反馈子需求（req_type="bug"）复用现有 bug 链路，但开发基准分支 / MR 目标分支
改用创建反馈时按系统快照下来的迭代分支（父需求各系统完成的 DevTask 分支）。
"""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from .config import get_settings
from .crypto import decrypt
from .gitlab import GitlabClient, client_ctx
from .models import DevGroup, DevTask, Requirement, RequirementSystem, System

log = logging.getLogger(__name__)

# GitLab 查询总预算：默认 httpx connect 10s + GET 重试退避 1+2+4s 会拖到 ~47s/次，
# 派发/评审入队是同步请求链路，必须用短超时兜底降级（None/回退基准分支）
GITLAB_BASELINE_TIMEOUT_S = 8.0


def iteration_branch(req: Requirement, system_id: int | None) -> str | None:
    """需求在某系统上的迭代分支快照（JSON key 统一用字符串 system_id）。"""
    branches = req.iteration_branches or {}
    if not isinstance(branches, dict):
        return None
    return branches.get(str(system_id)) or branches.get(system_id)


def task_base_branch(req: Requirement, project: System) -> str:
    """开发任务工作区的基准分支。

    优先级：迭代快照 > 系统 AI 开发基准分支 > MR 目标分支 > 项目默认分支。
    兜底刻意与 mr_target_branch 同源：worktree 基准与 MR 目标一致才不会把
    两个分支之间的历史差异混进 MR（例如 master → nightly_test 的跨分支 diff）。
    """
    return (
        iteration_branch(req, project.id)
        or project.dev_base_branch
        or project.mr_target_branch
        or project.default_branch
    )


def mr_target_branch(req: Requirement | None, project: System) -> str:
    """MR 目标分支：有迭代快照用快照，否则项目配置的 MR 目标分支（再退回默认分支）。

    一致性约束：无显式配置/快照差异时，task_base_branch 与此函数返回值必须一致；
    系统保存与任务入队都会校验这一点（AI 开发基准分支留空或与 MR 目标相同）。
    """
    if req is not None:
        branch = iteration_branch(req, project.id)
        if branch:
            return branch
    return project.mr_target_branch or project.default_branch


async def previous_mr_baseline(
    db: AsyncSession,
    req: Requirement,
    project: System,
    group: DevGroup | None,
    *,
    timeout: float | None = None,
) -> dict | None:
    """返工接续基线：该需求该仓最近一个带 MR 的 DevTask 决定本轮开发基线。

    - 上轮 MR 仍 opened → 复用其 source_branch @ sha（增量改在上一轮分支之上）；
    - 上轮 MR 已 merged → 用 MR 目标分支当前 head；
    - 已 closed / 无历史 MR / 无 GitLab 配置、查询失败或超时 → 返回 None，调用方回落 task_base_branch。
    不阻塞派发：任何查询异常/超时只记日志。
    """
    cond = DevTask.system_id == project.id
    if project.id == req.system_id:
        # 老任务的 system_id 为空时归属需求主仓
        cond = or_(DevTask.system_id == project.id, DevTask.system_id.is_(None))
    task = await db.scalar(
        select(DevTask)
        .where(
            DevTask.requirement_id == req.id,
            cond,
            DevTask.mr_iid.is_not(None),
        )
        .order_by(DevTask.id.desc())
        .limit(1)
    )
    if task is None or not task.mr_iid:
        return None
    if not group or not group.gitlab_base_url or not group.gitlab_token_enc:
        return None
    token = decrypt(get_settings().secret_key, group.gitlab_token_enc)
    if not token:
        return None
    gl = GitlabClient(group.gitlab_base_url, token)
    budget = GITLAB_BASELINE_TIMEOUT_S if timeout is None else max(
        0.05, min(timeout, GITLAB_BASELINE_TIMEOUT_S)
    )

    async def _query() -> dict | None:
        async with client_ctx() as client:
            mr = await gl.mr_detail(client, project.gitlab_project_id, task.mr_iid)
            state = (mr or {}).get("state")
            if state == "opened":
                source = (mr.get("source_branch") or "").strip()
                sha = (mr.get("sha") or "").strip()
                if not source or not sha:
                    log.warning(
                        "上一轮 MR !%s 信息不完整（source_branch/sha 缺失），回落到基准分支",
                        task.mr_iid,
                    )
                    return None
                return {
                    "mr_iid": task.mr_iid,
                    "base_branch": source,
                    "base_sha": sha,
                    "task_id": task.id,
                }
            if state == "merged":
                target = mr_target_branch(req, project)
                sha = await gl.branch_head_sha(client, project.gitlab_project_id, target)
                if not sha:
                    log.warning(
                        "上一轮 MR !%s 已合并但取不到目标分支 %s 的 head，回落到基准分支",
                        task.mr_iid,
                        target,
                    )
                    return None
                return {
                    "merged_mr_iid": task.mr_iid,
                    "base_branch": target,
                    "base_sha": sha,
                    "task_id": task.id,
                }
            # closed 或其他状态：忽略，调用方回落 task_base_branch
            return None

    try:
        return await asyncio.wait_for(_query(), timeout=budget)
    except asyncio.TimeoutError:
        log.warning(
            "查询上一轮 MR 基线超时（>%.1fs，req=%s project=%s mr=!%s），回落到基准分支",
            budget,
            req.id,
            project.path,
            task.mr_iid,
        )
        return None
    except Exception:  # noqa: BLE001 GitLab 不可达不阻塞派发
        log.warning(
            "查询上一轮 MR 基线失败（req=%s project=%s mr=!%s），回落到基准分支",
            req.id,
            project.path,
            task.mr_iid,
            exc_info=True,
        )
        return None


async def snapshot_iteration_branches(
    db: AsyncSession, parent: Requirement, systems: list[System]
) -> dict[str, str]:
    """创建 Bug 反馈时快照迭代分支；后续轮次直接继承父需求已有快照（即根需求快照）。"""
    existing = parent.iteration_branches or {}
    if isinstance(existing, dict) and existing:
        return {
            str(s.id): b
            for s in systems
            if (b := iteration_branch(parent, s.id))
        }
    from .jobs import MR_CLOSED_MARK

    snapshot: dict[str, str] = {}
    for s in systems:
        cond = DevTask.system_id == s.id
        if s.id == parent.system_id:
            # 老任务的 system_id 为空时归属需求主仓
            cond = or_(DevTask.system_id == s.id, DevTask.system_id.is_(None))
        t = await db.scalar(
            select(DevTask)
            .where(
                DevTask.requirement_id == parent.id,
                cond,
                DevTask.status == "done",
                DevTask.branch.is_not(None),
            )
            .order_by(
                func.coalesce(DevTask.merged_at, DevTask.updated_at, DevTask.created_at).desc(),
                DevTask.id.desc(),
            )
        )
        usable = t is not None and bool(t.branch) and not (t.error or "").startswith(MR_CLOSED_MARK)
        snapshot[str(s.id)] = (t.branch if usable and t else None) or s.mr_target_branch
    return snapshot


async def deploy_allowed_refs(db: AsyncSession, project: System) -> list[str]:
    """部署事件允许的分支：项目配置 + 当前需求快照的迭代分支。"""
    allowed = list(project.deploy_refs or [project.mr_target_branch])
    linked = select(RequirementSystem.requirement_id).where(
        RequirementSystem.system_id == project.id
    )
    rows = (
        await db.scalars(
            select(Requirement).where(
                or_(Requirement.system_id == project.id, Requirement.id.in_(linked)),
                Requirement.iteration_branches.is_not(None),
                Requirement.status != "archived",
            )
        )
    ).all()
    for r in rows:
        b = iteration_branch(r, project.id)
        if b and b not in allowed:
            allowed.append(b)
    return allowed
