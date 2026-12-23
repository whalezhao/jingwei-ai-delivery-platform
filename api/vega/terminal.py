"""需求终态（online）判定：全部任务合入 + 每个涉及系统部署成功 + QA 测试执行完成。

MR 合入不再直接置 online；需求保持 confirmed，等部署触发 QA、测试跑完后
由 `mark_requirement_terminal` 重新评估（部署事件处理 / merge_poll / 定时轮询都会调）。
不改表结构：QA 表在 vega 侧只读，SQLite 测试库没有 qa_* 表时按「尚未测试」处理。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import bindparam, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .models import (
    DeployEvent,
    DevGroup,
    DevTask,
    NotifyLog,
    Person,
    Requirement,
    RunnerTask,
    System,
)
from .notify import merge_mentions, notify, project_owners, qa_owners

log = logging.getLogger(__name__)

# MR 被关闭的哨兵文案；与 jobs/工作台共用同一口径
MR_CLOSED_MARK = "MR 被关闭"
# 无 QA 测试任务通知的原因码；notify_log 同时充当「已按无测试任务处理」的幂等标记
NO_QA_TASK_REASON = "requirement_no_qa_task"

ACTIVE_RUNNER_TASK_STATUSES = ("queued", "claimed", "running")
ACTIVE_DEPLOY_STATUSES = ("created", "pending", "preparing", "running")
QA_ACTIVE_RUN_STATUSES = ("queued", "preparing", "running", "parsing")
# 测试执行完成（含用例失败）即算测试门槛通过；cancelled/empty/excluded/partial/failed 不算
QA_TERMINAL_STATUSES = ("completed", "completed_with_failures")


def as_utc(dt: datetime | None) -> datetime | None:
    """SQLite 读回的时间不带时区；比较前统一补成 UTC。"""
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def task_state(t: DevTask) -> str | None:
    """单任务终态：merged / failed / closed；None=还在流水线上（与工作台 task_outcome 同口径）。"""
    if t.status == "failed":
        return "failed"
    if t.status == "done":
        if (t.error or "").startswith(MR_CLOSED_MARK):
            return "closed"
        return "merged"
    return None


def involved_systems(req: Requirement, tasks: list[DevTask]) -> set[int]:
    return {t.system_id or req.system_id for t in tasks}


def merged_by_system(req: Requirement, tasks: list[DevTask]) -> dict[int, datetime]:
    out: dict[int, datetime] = {}
    for t in tasks:
        if task_state(t) != "merged":
            continue
        ts = as_utc(t.merged_at or t.updated_at)
        sid = t.system_id or req.system_id
        if sid not in out or ts > out[sid]:
            out[sid] = ts
    return out


def _derived_qa_status(statuses: list[str], real_failed: int, excluded_runs: int) -> str:
    """口径对齐 qa/app/api/batches.py:derive_status。"""
    if not statuses:
        return "empty"
    if any(s in QA_ACTIVE_RUN_STATUSES for s in statuses):
        return "running"
    if all(s == "cancelled" for s in statuses):
        return "cancelled"
    succeeded = sum(1 for s in statuses if s == "succeeded")
    if succeeded == 0:
        return "excluded" if excluded_runs == len(statuses) else "failed"
    if succeeded < len(statuses):
        return "partial"
    return "completed_with_failures" if real_failed else "completed"


async def qa_state_map(
    db: AsyncSession, req_ids: list[int]
) -> tuple[dict[int, str | None], set[int]]:
    """每个需求最新 QA 批次的聚合状态 + 仍有活跃 QA run 的需求集合。

    shortcut: 测试库（SQLite）没有 qa_* 表 → 全部按无测试处理。
    """
    if not req_ids:
        return {}, set()
    latest_sql = text(
        """
        SELECT t.requirement_id, r.status, r.failed, r.failure_kind
        FROM qa_test_tasks t
        JOIN qa_run_batches b ON b.task_id = t.id
        LEFT JOIN qa_runs r ON r.batch_id = b.id
        WHERE t.requirement_id IN :ids
          AND b.id = (
            SELECT b2.id FROM qa_run_batches b2
            JOIN qa_test_tasks t2 ON t2.id = b2.task_id
            WHERE t2.requirement_id = t.requirement_id
            ORDER BY b2.created_at DESC, b2.id DESC LIMIT 1
          )
        """
    ).bindparams(bindparam("ids", expanding=True))
    active_sql = text(
        """
        SELECT DISTINCT t.requirement_id
        FROM qa_runs r
        JOIN qa_run_batches b ON b.id = r.batch_id
        JOIN qa_test_tasks t ON t.id = b.task_id
        WHERE t.requirement_id IN :ids AND r.status IN :active
        """
    ).bindparams(bindparam("ids", expanding=True), bindparam("active", expanding=True))
    try:
        rows = (await db.execute(latest_sql, {"ids": req_ids})).all()
        active_rows = (
            await db.execute(
                active_sql, {"ids": req_ids, "active": list(QA_ACTIVE_RUN_STATUSES)}
            )
        ).scalars().all()
    except Exception:  # noqa: BLE001 测试库/表缺失
        return {}, set()
    buckets: dict[int, dict] = {}
    for rid, status, failed, failure_kind in rows:
        b = buckets.setdefault(rid, {"statuses": [], "real_failed": 0, "excluded": 0})
        if status is None:
            continue
        b["statuses"].append(status)
        b["real_failed"] += int(failed or 0)
        if failure_kind:
            b["excluded"] += 1
            b["real_failed"] -= int(failed or 0)
    out: dict[int, str | None] = {}
    for rid, b in buckets.items():
        out[rid] = _derived_qa_status(b["statuses"], b["real_failed"], b["excluded"])
    return out, set(active_rows)


async def no_qa_task_noticed_ids(
    db: AsyncSession, reqs: list[Requirement]
) -> set[int]:
    """已发送过「无测试任务」通知的需求 id 集合（notify_log 幂等标记）。

    通知正文固定含 `需求 {code}《`，按该前缀匹配，避免 code 互为前缀时误判。
    """
    if not reqs:
        return set()
    try:
        contents = (
            await db.scalars(
                select(NotifyLog.content).where(NotifyLog.reason == NO_QA_TASK_REASON)
            )
        ).all()
    except Exception:  # noqa: BLE001 测试库/表缺失
        return set()
    by_code = {r.code: r.id for r in reqs}
    out: set[int] = set()
    for content in contents:
        text_value = content or ""
        for code, rid in by_code.items():
            if f"需求 {code}《" in text_value:
                out.add(rid)
    return out


async def no_qa_task_noticed(db: AsyncSession, req: Requirement) -> bool:
    return req.id in await no_qa_task_noticed_ids(db, [req])


async def deploy_facts(
    db: AsyncSession, system_ids: set[int]
) -> tuple[set[int], dict[int, datetime]]:
    """返回 (有活跃部署事件的系统集合, 每个系统最近一次成功部署时间)。"""
    if not system_ids:
        return set(), {}
    active = set(
        (
            await db.scalars(
                select(DeployEvent.system_id).where(
                    DeployEvent.system_id.in_(system_ids),
                    DeployEvent.status.in_(ACTIVE_DEPLOY_STATUSES),
                )
            )
        ).all()
    )
    rows = (
        await db.execute(
            select(DeployEvent.system_id, DeployEvent.deployed_at)
            .where(
                DeployEvent.system_id.in_(system_ids),
                DeployEvent.status == "success",
            )
            .order_by(DeployEvent.deployed_at)
        )
    ).all()
    last: dict[int, datetime] = {}
    for sid, deployed_at in rows:
        if sid in system_ids:
            last[sid] = deployed_at
    return active, last


# 兼容旧内部名（供既有调用/测试引用）
_involved_systems = involved_systems
_merged_by_system = merged_by_system
_deploy_facts = deploy_facts


@dataclass
class GateResult:
    ready: bool
    reasons: list[str] = field(default_factory=list)
    no_qa_task: bool = False


def _gate(
    req: Requirement,
    tasks: list[DevTask],
    *,
    qa_status: str | None,
    qa_active: bool,
    runner_active: bool,
    active_deploy: set[int],
    last_deploy: dict[int, datetime],
    no_qa_task: bool = False,
) -> GateResult:
    reasons: list[str] = []
    if not tasks:
        return GateResult(False, ["no_tasks"])
    states = [task_state(t) for t in tasks]
    if "closed" in states:
        return GateResult(False, ["mr_closed"])
    if "failed" in states:
        return GateResult(False, ["task_failed"])
    if any(s is None for s in states):
        return GateResult(False, ["not_all_merged"])

    involved = involved_systems(req, tasks)
    merged = merged_by_system(req, tasks)
    fallback = max(merged.values()) if merged else None
    for sid in sorted(involved):
        merge_at = as_utc(merged.get(sid, fallback))
        deployed_at = as_utc(last_deploy.get(sid))
        if merge_at is None or deployed_at is None or deployed_at < merge_at:
            reasons.append(f"deploy:{sid}")
    if active_deploy & involved:
        reasons.append("deploy_running")
    if runner_active:
        reasons.append("runner_active")
    if qa_active:
        reasons.append("qa_running")
    # 无 QA 测试任务路径：已通知测试负责人（notify_log 有标记）且没有任何 QA 批次时，
    # 不再要求 qa_status 终态；部署门槛仍需全部满足，避免未部署就误放行。
    if not (no_qa_task and qa_status is None):
        if qa_status not in QA_TERMINAL_STATUSES:
            reasons.append(f"qa:{qa_status or 'missing'}")
    return GateResult(not reasons, reasons, no_qa_task=no_qa_task)


async def requirement_gate(
    db: AsyncSession, req: Requirement, tasks: list[DevTask] | None = None
) -> GateResult:
    """单个需求的三重门槛检查（只读，不改状态）。"""
    if tasks is None:
        tasks = list(
            (await db.scalars(select(DevTask).where(DevTask.requirement_id == req.id))).all()
        )
    if not tasks:
        return GateResult(False, ["no_tasks"])
    if any(task_state(t) != "merged" for t in tasks):
        return _gate(
            req,
            tasks,
            qa_status=None,
            qa_active=False,
            runner_active=False,
            active_deploy=set(),
            last_deploy={},
        )
    ids = [req.id]
    task_ids = [t.id for t in tasks]
    task_owner = {t.id: req.id for t in tasks}
    qa_map, qa_active_set = await qa_state_map(db, ids)
    active_runner = await _runner_active_reqs(db, ids, task_ids, task_owner)
    involved = involved_systems(req, tasks)
    active_deploy, last_deploy = await deploy_facts(db, involved)
    no_qa_task = req.id in await no_qa_task_noticed_ids(db, [req])
    return _gate(
        req,
        tasks,
        qa_status=qa_map.get(req.id),
        qa_active=req.id in qa_active_set,
        runner_active=req.id in active_runner,
        active_deploy=active_deploy,
        last_deploy=last_deploy,
        no_qa_task=no_qa_task,
    )


async def _runner_active_reqs(
    db: AsyncSession, req_ids: list[int], task_ids: list[int], task_owner: dict[int, int]
) -> set[int]:
    cond = RunnerTask.requirement_id.in_(req_ids)
    if task_ids:
        cond = or_(cond, RunnerTask.dev_task_id.in_(task_ids))
    rows = (
        await db.execute(
            select(RunnerTask.requirement_id, RunnerTask.dev_task_id).where(
                RunnerTask.status.in_(ACTIVE_RUNNER_TASK_STATUSES), cond
            )
        )
    ).all()
    blocked: set[int] = set()
    for rid, tid in rows:
        if rid in req_ids:
            blocked.add(rid)
        if tid in task_owner:
            blocked.add(task_owner[tid])
    return blocked


async def terminal_ready_map(
    db: AsyncSession, reqs: list[Requirement], tasks_by_req: dict[int, list[DevTask]]
) -> dict[int, bool]:
    """批量判定「全部任务已合入」的需求是否满足终态门槛（工作台退场用）。"""
    candidates: list[tuple[Requirement, list[DevTask]]] = []
    for r in reqs:
        tasks = tasks_by_req.get(r.id, [])
        if tasks and all(task_state(t) == "merged" for t in tasks):
            candidates.append((r, tasks))
    if not candidates:
        return {}
    ids = [r.id for r, _ in candidates]
    task_ids = [t.id for _, tasks in candidates for t in tasks]
    task_owner = {t.id: r.id for r, tasks in candidates for t in tasks}
    qa_map, qa_active = await qa_state_map(db, ids)
    active_runner = await _runner_active_reqs(db, ids, task_ids, task_owner)
    involved: set[int] = set()
    for r, tasks in candidates:
        involved |= involved_systems(r, tasks)
    active_deploy, last_deploy = await deploy_facts(db, involved)
    no_qa_task_ids = await no_qa_task_noticed_ids(db, [r for r, _ in candidates])
    out: dict[int, bool] = {}
    for r, tasks in candidates:
        gate = _gate(
            r,
            tasks,
            qa_status=qa_map.get(r.id),
            qa_active=r.id in qa_active,
            runner_active=r.id in active_runner,
            active_deploy=active_deploy,
            last_deploy=last_deploy,
            no_qa_task=r.id in no_qa_task_ids,
        )
        out[r.id] = gate.ready
    return out


async def _notify_online(
    db: AsyncSession, req: Requirement, *, no_qa_task: bool = False
) -> None:
    system = await db.get(System, req.system_id)
    group = await db.get(DevGroup, system.group_id) if system else None
    if not system or not group:
        await db.commit()
        return
    people: list[Person] = []
    if req.claimant_id:
        claimant = await db.get(Person, req.claimant_id)
        if claimant:
            people.append(claimant)
    people.extend(await project_owners(db, system.id))
    people.extend(await qa_owners(db, system.id))
    tail = "（无 QA 测试）" if no_qa_task else "，部署成功且测试完成"
    await notify(
        db,
        group,
        f"🎉 需求 {req.code}《{req.title}》已上线：任务全部合入，部署成功{tail}",
        reason="requirement_online",
        mention=merge_mentions(*people),
    )


async def mark_requirement_terminal(
    db: AsyncSession, req_id: int, *, notify_online: bool = True
) -> bool:
    """按三重门槛重评估需求；满足则置 online 并通知，幂等。
    全部任务合入但部署/测试未完成：保持（或落入）confirmed 非终态。"""
    req = await db.get(Requirement, req_id)
    if req is None or req.status == "archived":
        return False
    tasks = list(
        (await db.scalars(select(DevTask).where(DevTask.requirement_id == req.id))).all()
    )
    if not tasks or any(task_state(t) != "merged" for t in tasks):
        return False
    if req.status != "online" and req.status != "confirmed":
        req.status = "confirmed"
        await db.commit()
    gate = await requirement_gate(db, req, tasks)
    if not gate.ready:
        return False
    if req.status == "online":
        return True
    req.status = "online"
    if notify_online:
        await _notify_online(db, req, no_qa_task=gate.no_qa_task)
    else:
        await db.commit()
    log.info("requirement %s promoted to online", req.code)
    return True


async def poll_requirements(db: AsyncSession) -> dict:
    """定时轮询：已全部合入的 confirmed 需求，部署与 QA 都完成后置 online。"""
    reqs = list(
        (
            await db.scalars(select(Requirement).where(Requirement.status == "confirmed"))
        ).all()
    )
    if not reqs:
        return {"checked": 0, "promoted": 0}
    ids = [r.id for r in reqs]
    tasks = list((await db.scalars(select(DevTask).where(DevTask.requirement_id.in_(ids)))).all())
    by_req: dict[int, list[DevTask]] = {}
    for t in tasks:
        by_req.setdefault(t.requirement_id, []).append(t)
    checked = promoted = 0
    for r in reqs:
        ts = by_req.get(r.id, [])
        if not ts or any(task_state(t) != "merged" for t in ts):
            continue
        checked += 1
        if await mark_requirement_terminal(db, r.id):
            promoted += 1
    # 多系统需求在「全部系统部署齐」之前会被部署事件跳过；事件已 handled 后靠轮询补评估，
    # 以便后续部署/状态恢复后仍能触发测试或无测试任务通知（内部判重保证幂等）。
    from .deploy import reevaluate_pending_deployments

    reevaluated = await reevaluate_pending_deployments(db)
    return {"checked": checked, "promoted": promoted, "reevaluated": reevaluated}


async def repair_online_requirements(
    db: AsyncSession, req_ids: list[int] | None = None, *, apply: bool = False
) -> list[dict]:
    """找出/修复「错误 online」：不满足三重门槛的 online 需求回退为 confirmed。

    默认 dry-run，只返回报告；apply=True 才落库。只动指定/异常行，不碰其他数据。
    """
    q = select(Requirement).where(Requirement.status == "online")
    if req_ids:
        q = q.where(Requirement.id.in_(req_ids))
    reqs = list((await db.scalars(q)).all())
    report: list[dict] = []
    for req in reqs:
        gate = await requirement_gate(db, req)
        if gate.ready:
            continue
        report.append({"id": req.id, "code": req.code, "reasons": gate.reasons})
        if apply:
            req.status = "confirmed"
    if apply and report:
        await db.commit()
    return report


def _main() -> None:
    parser = argparse.ArgumentParser(description="检查/修复错误标记为 online 的需求")
    parser.add_argument("--apply", action="store_true", help="真正把异常 online 回退为 confirmed")
    parser.add_argument("--id", type=int, action="append", dest="ids", help="只处理指定需求 id")
    args = parser.parse_args()

    async def _run() -> None:
        from .db import sessionmaker

        async with sessionmaker()() as s:
            report = await repair_online_requirements(s, args.ids, apply=args.apply)
            print(json.dumps({"applied": args.apply, "items": report}, ensure_ascii=False))

    asyncio.run(_run())


if __name__ == "__main__":
    _main()
