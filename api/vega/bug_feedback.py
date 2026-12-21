"""Bug 反馈与修复流程的共享逻辑：迭代分支快照、分支覆盖口径、部署分支白名单。

Bug 反馈子需求（req_type="bug"）复用现有 bug 链路，但开发基准分支 / MR 目标分支
改用创建反馈时按系统快照下来的迭代分支（父需求各系统完成的 DevTask 分支）。
"""

from __future__ import annotations

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import DevTask, Requirement, RequirementSystem, System


def iteration_branch(req: Requirement, system_id: int | None) -> str | None:
    """需求在某系统上的迭代分支快照（JSON key 统一用字符串 system_id）。"""
    branches = req.iteration_branches or {}
    if not isinstance(branches, dict):
        return None
    return branches.get(str(system_id)) or branches.get(system_id)


def task_base_branch(req: Requirement, project: System) -> str:
    """开发任务工作区的基准分支：迭代快照 > 系统 AI 开发基准分支 > 项目默认分支。"""
    return (
        iteration_branch(req, project.id)
        or project.dev_base_branch
        or project.default_branch
    )


def mr_target_branch(req: Requirement | None, project: System) -> str:
    """MR 目标分支：有迭代快照用快照，否则项目配置的 MR 目标分支。"""
    if req is None:
        return project.mr_target_branch
    return iteration_branch(req, project.id) or project.mr_target_branch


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
