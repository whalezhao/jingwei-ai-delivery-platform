"""执行批次 —— 用户视角的「一次执行」。

一次执行可能拆成多个 midscene 进程（run），但用户看到的是「我点了一次」。
这一层把两者对上：执行记录按批次展示，每行带各功能的通过情况，点进去再下钻到
各 run → 用例结果 → midscene 报告（叶子节点）。
"""

import hashlib
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from sqlalchemy import func, select, update

from ..deps import CurrentPerson, DbSession, require_system_access
from ..models import (
    AiCheck,
    BatchReportSignoff,
    CaseResult,
    DevGroup,
    Feature,
    Person,
    Requirement,
    Run,
    RunBatch,
    System,
    TaskCase,
    TaskFeature,
    TestCase,
    TestTask,
)
from ..quality_gate import evaluate_gate
from ..schemas import (
    BatchDetailOut,
    BatchListOut,
    BatchPinIn,
    BatchSignoffInfo,
    BatchSignoffOut,
    SignoffIn,
)
from ..taskstatus import refresh_task_status
from .runs import _resolve_data_path
from .task_common import (
    active_task_ids,
    delete_batches,
    failed_case_ids,
    purge_artifacts,
    spawn_runs,
    trim_task_batches,
)

router = APIRouter(prefix="/api/batches", tags=["batches"])

ACTIVE_RUN_STATUSES = ("queued", "preparing", "running", "parsing")


def derive_status(statuses: list[str], real_failed: int, excluded_runs: int) -> str:
    """批次状态由它的 runs 现算，不落库 —— 存一份就多一处会不一致的地方。

    刻意区分 completed 与 completed_with_failures：执行跑完了和用例通过是两件事。
    real_failed 已经扣掉了「非用例原因」（模型额度/配置/网络）导致的失败。
    """
    if not statuses:
        return "empty"
    if any(s in ACTIVE_RUN_STATUSES for s in statuses):
        return "running"
    if all(s == "cancelled" for s in statuses):
        return "cancelled"

    succeeded = sum(1 for s in statuses if s == "succeeded")
    if succeeded == 0:
        return "excluded" if excluded_runs == len(statuses) else "failed"
    if succeeded < len(statuses):
        return "partial"
    return "completed_with_failures" if real_failed else "completed"


def _scope(
    *,
    system_id: int | None,
    task_id: uuid.UUID | None,
    trigger: str | None,
    name: str | None,
    project_id: int | None = None,
    group_id: int | None = None,
    requirement_id: int | None = None,
) -> list:
    conditions = []
    if system_id is not None:
        conditions.append(RunBatch.system_id == system_id)
    if task_id is not None:
        conditions.append(RunBatch.task_id == task_id)
    if trigger:
        conditions.append(RunBatch.trigger == trigger)
    if name:
        conditions.append(RunBatch.name.ilike(f"%{name}%"))
    if group_id is not None:
        conditions.append(
            RunBatch.system_id.in_(select(System.id).where(System.group_id == group_id))
        )
    if project_id is not None:
        conditions.append(
            RunBatch.system_id.in_(
                select(System.id)
                .join(DevGroup, DevGroup.id == System.group_id)
                .where(DevGroup.project_id == project_id)
            )
        )
    if requirement_id is not None:
        conditions.append(
            RunBatch.task_id.in_(
                select(TestTask.id).where(TestTask.requirement_id == requirement_id)
            )
        )
    return conditions


async def _run_aggregates(db, batch_ids: list[uuid.UUID]) -> dict:
    """按批次聚合 runs。"""
    if not batch_ids:
        return {}
    rows = (
        await db.execute(
            select(
                Run.batch_id,
                func.count(Run.id),
                func.coalesce(func.sum(Run.total), 0),
                func.coalesce(func.sum(Run.passed), 0),
                func.coalesce(func.sum(Run.failed), 0),
                func.min(Run.started_at),
                func.max(Run.ended_at),
                func.coalesce(func.sum(Run.duration_ms), 0),
                func.array_agg(Run.status),
                func.count(Run.id).filter(Run.failure_kind.is_not(None)),
                func.coalesce(
                    func.sum(Run.failed).filter(Run.failure_kind.is_not(None)), 0
                ),
            )
            .where(Run.batch_id.in_(batch_ids))
            .group_by(Run.batch_id)
        )
    ).all()
    return {
        row[0]: {
            "runs": int(row[1]),
            "total": int(row[2]),
            "passed": int(row[3]),
            "failed": int(row[4]),
            "started_at": row[5],
            "ended_at": row[6],
            # 批次耗时是墙钟跨度，不是各 run 耗时之和 —— 分片并行时求和会重复计算
            "duration_ms": (
                int((row[6] - row[5]).total_seconds() * 1000)
                if row[5] is not None and row[6] is not None
                else int(row[7])
            ),
            "statuses": list(row[8]),
            "excluded_runs": int(row[9]),
            "excluded_failed": int(row[10]),
        }
        for row in rows
    }


async def _feature_breakdown(db, batch_ids: list[uuid.UUID]) -> dict:
    """按「批次 × 功能」聚合用例结果 —— 执行记录每行要显示的多个功能状态。"""
    if not batch_ids:
        return {}
    rows = (
        await db.execute(
            select(
                Run.batch_id,
                Feature.id,
                Feature.name,
                Feature.stage,
                func.count(CaseResult.id),
                func.count(CaseResult.id).filter(CaseResult.status == "success"),
                func.count(CaseResult.id).filter(CaseResult.status == "failed"),
            )
            .join(Run, Run.id == CaseResult.run_id)
            .join(TestCase, TestCase.id == CaseResult.test_case_id)
            .join(Feature, Feature.id == TestCase.feature_id)
            .where(Run.batch_id.in_(batch_ids))
            .group_by(Run.batch_id, Feature.id, Feature.name, Feature.stage)
            .order_by(Feature.name)
        )
    ).all()
    out: dict[uuid.UUID, list[dict]] = {}
    for batch_id, fid, fname, fstage, total, passed, failed in rows:
        out.setdefault(batch_id, []).append(
            {
                "feature_id": str(fid),
                "name": fname,
                "stage": fstage,
                "total": int(total),
                "passed": int(passed),
                "failed": int(failed),
            }
        )
    return out


async def _task_info(db, task_ids: list[uuid.UUID]) -> dict[uuid.UUID, dict]:
    """批次对应的上游测试任务。"""
    if not task_ids:
        return {}
    tasks = list(
        (await db.execute(select(TestTask).where(TestTask.id.in_(task_ids)))).scalars()
    )
    if not tasks:
        return {}
    feature_counts = dict(
        (
            await db.execute(
                select(TaskFeature.task_id, func.count())
                .where(TaskFeature.task_id.in_(task_ids))
                .group_by(TaskFeature.task_id)
            )
        ).all()
    )
    case_counts = dict(
        (
            await db.execute(
                select(TaskCase.task_id, func.count())
                .where(TaskCase.task_id.in_(task_ids))
                .group_by(TaskCase.task_id)
            )
        ).all()
    )
    req_ids = {t.requirement_id for t in tasks if t.requirement_id is not None}
    requirements: dict[int, Requirement] = {}
    if req_ids:
        requirements = {
            row.id: row
            for row in (
                await db.execute(select(Requirement).where(Requirement.id.in_(req_ids)))
            ).scalars()
        }
    return {
        task.id: {
            "task_name": task.name,
            "task_type": task.type,
            "task_status": task.status,
            "task_feature_count": int(feature_counts.get(task.id, 0)),
            "task_case_count": int(case_counts.get(task.id, 0)),
            "requirement_id": task.requirement_id,
            "requirement_code": (
                requirements[task.requirement_id].code
                if task.requirement_id in requirements
                else None
            ),
            "requirement_title": (
                requirements[task.requirement_id].title
                if task.requirement_id in requirements
                else None
            ),
            "deploy_event_id": task.deploy_event_id,
        }
        for task in tasks
    }


async def _ai_verdicts(
    db, batch_ids: list[uuid.UUID]
) -> dict[uuid.UUID, tuple[str, str | None]]:
    """每个批次最新一次的 AI 结论 —— 执行记录列表上直接能看到 AI 的判断。"""
    if not batch_ids:
        return {}
    rows = (
        await db.execute(
            select(AiCheck.entity_id, AiCheck.status, AiCheck.verdict)
            .where(AiCheck.entity_type == "batch", AiCheck.entity_id.in_(batch_ids))
            .order_by(AiCheck.entity_id, AiCheck.created_at.desc())
        )
    ).all()
    out: dict[uuid.UUID, tuple[str, str | None]] = {}
    for entity_id, status, verdict in rows:
        out.setdefault(entity_id, (status, verdict))
    return out


def _batch_item(batch: RunBatch, agg: dict, task: dict, ai: tuple) -> dict:
    statuses = agg.get("statuses", [])
    return {
        "id": batch.id,
        "task_id": batch.task_id,
        "task_name": task.get("task_name"),
        "task_type": task.get("task_type"),
        "task_status": task.get("task_status"),
        "task_feature_count": task.get("task_feature_count", 0),
        "task_case_count": task.get("task_case_count", 0),
        "requirement_id": task.get("requirement_id"),
        "requirement_code": task.get("requirement_code"),
        "requirement_title": task.get("requirement_title"),
        "deploy_event_id": task.get("deploy_event_id"),
        "ai_status": ai[0],
        "ai_verdict": ai[1],
        "system_id": batch.system_id,
        "name": batch.name,
        "trigger": batch.trigger,
        "environment_name": batch.environment_name,
        "pinned": batch.pinned,
        "parent_batch_id": batch.parent_batch_id,
        "created_at": batch.created_at,
        "started_at": agg.get("started_at"),
        "ended_at": agg.get("ended_at"),
        "duration_ms": agg.get("duration_ms", 0),
        "runs": agg.get("runs", 0),
        "total": agg.get("total", 0),
        "passed": agg.get("passed", 0),
        "failed": agg.get("failed", 0),
        "excluded_runs": agg.get("excluded_runs", 0),
        "gate_status": batch.gate_status,
        "status": derive_status(
            statuses,
            real_failed=agg.get("failed", 0) - agg.get("excluded_failed", 0),
            excluded_runs=agg.get("excluded_runs", 0),
        ),
    }


@router.get("", response_model=BatchListOut)
async def list_batches(
    user: CurrentPerson,
    db: DbSession,
    system_id: int | None = None,
    task_id: uuid.UUID | None = None,
    trigger: str | None = None,
    name: str | None = None,
    project_id: int | None = None,
    group_id: int | None = None,
    requirement_id: int | None = None,
    limit: int = Query(default=50, le=200),
    offset: int = 0,
) -> BatchListOut:
    # 所有系统对登录用户只读可见（require_system_access 只校验系统存在），
    # 不传 system_id 就是跨系统执行记录列表（QA 子站「执行记录」页）。
    if system_id is not None:
        await require_system_access(db, system_id, user)
    conditions = _scope(
        system_id=system_id,
        task_id=task_id,
        trigger=trigger,
        name=name,
        project_id=project_id,
        group_id=group_id,
        requirement_id=requirement_id,
    )
    total = (
        await db.execute(select(func.count(RunBatch.id)).where(*conditions))
    ).scalar_one()
    batches = list(
        (
            await db.execute(
                select(RunBatch)
                .where(*conditions)
                .order_by(RunBatch.created_at.desc())
                .limit(limit)
                .offset(offset)
            )
        ).scalars()
    )

    ids = [b.id for b in batches]
    aggregates = await _run_aggregates(db, ids)
    features = await _feature_breakdown(db, ids)
    task_info = await _task_info(db, [b.task_id for b in batches if b.task_id])
    ai_verdicts = await _ai_verdicts(db, ids)

    items = []
    for batch in batches:
        item = _batch_item(
            batch,
            aggregates.get(batch.id, {}),
            task_info.get(batch.task_id, {}) if batch.task_id else {},
            ai_verdicts.get(batch.id, (None, None)),
        )
        item["features"] = features.get(batch.id, [])
        items.append(item)
    return BatchListOut(items=items, total=total)


@router.get("/{batch_id}", response_model=BatchDetailOut)
async def get_batch(
    batch_id: uuid.UUID, user: CurrentPerson, db: DbSession
) -> BatchDetailOut:
    batch = await db.get(RunBatch, batch_id)
    if batch is None:
        raise HTTPException(404, "执行记录不存在")
    await require_system_access(db, batch.system_id, user)

    runs = list(
        (
            await db.execute(
                select(Run, System.name)
                .outerjoin(System, System.id == Run.system_id)
                .where(Run.batch_id == batch_id)
                .order_by(Run.created_at)
            )
        ).all()
    )
    agg = (await _run_aggregates(db, [batch_id])).get(batch_id, {})
    features = await _feature_breakdown(db, [batch_id])
    task = (await _task_info(db, [batch.task_id] if batch.task_id else [])).get(
        batch.task_id, {}
    )
    ai = (await _ai_verdicts(db, [batch_id])).get(batch_id, (None, None))
    creator = await db.get(Person, batch.created_by) if batch.created_by else None

    task_row = await db.get(TestTask, batch.task_id) if batch.task_id else None
    gate = await evaluate_gate(db, batch, task_row)
    # 结论落库，CI 只读批次的 gate_status 就能判放行，不必重算
    if gate["status"] in {"passed", "failed", "no_data"} and (
        batch.gate_status != gate["status"] or batch.gate_detail != gate
    ):
        batch.gate_status = gate["status"]
        batch.gate_detail = gate
        await db.commit()

    item = _batch_item(batch, agg, task, ai)
    return BatchDetailOut(
        **item,
        gate=gate,
        created_by_name=creator.name if creator else None,
        features=features.get(batch_id, []),
        run_items=[
            {
                "id": run.id,
                "system_id": run.system_id,
                "system_name": system_name,
                "status": run.status,
                "total": run.total,
                "passed": run.passed,
                "failed": run.failed,
                "duration_ms": run.duration_ms,
                "model_name": run.model_name,
                "failure_kind": run.failure_kind,
                "environment_name": run.environment_name,
                "report_available": bool(run.report_html_path),
                "started_at": run.started_at,
                "shard_index": run.shard_index,
                "shard_count": run.shard_count,
            }
            for run, system_name in runs
        ],
    )


@router.post("/{batch_id}/pin")
async def set_batch_pinned(
    batch_id: uuid.UUID, body: BatchPinIn, user: CurrentPerson, db: DbSession
) -> dict:
    """冻结/解冻一条执行记录：冻结的不参与按任务自动清理。"""
    batch = await db.get(RunBatch, batch_id)
    if batch is None:
        raise HTTPException(404, "执行记录不存在")
    await require_system_access(db, batch.system_id, user, "member")
    batch.pinned = body.pinned
    await db.commit()
    return {"id": str(batch.id), "pinned": batch.pinned}


@router.delete("/{batch_id}", status_code=204)
async def delete_batch(batch_id: uuid.UUID, user: CurrentPerson, db: DbSession) -> None:
    """删除一条执行记录：run / 用例结果 / AI 结论 + 本机产物一并清掉。

    正在排队或跑着的不能删 —— worker 手里还攥着那个 run，删了它会写回到一个
    已经不存在的记录上。
    """
    batch = await db.get(RunBatch, batch_id)
    if batch is None:
        raise HTTPException(404, "执行记录不存在")
    await require_system_access(db, batch.system_id, user, "member")
    active = await db.scalar(
        select(Run.id)
        .where(Run.batch_id == batch_id, Run.status.in_(ACTIVE_RUN_STATUSES))
        .limit(1)
    )
    if active:
        raise HTTPException(409, "该执行还在排队或进行中，请先取消再删除")
    dirs, midscene_ids = await delete_batches(db, [batch_id])
    # 任务状态是 run 的聚合值：删完刷新，否则任务列表还显示上一次的结果
    if batch.task_id is not None:
        remaining = await db.scalar(
            select(func.count(Run.id)).where(Run.task_id == batch.task_id)
        )
        if remaining:
            await refresh_task_status(db, batch.task_id)
        else:
            await db.execute(
                update(TestTask)
                .where(TestTask.id == batch.task_id)
                .values(status="draft")
            )
    await db.commit()
    # 产物在数据库提交之后删：提交失败时文件还在，重试仍能对上
    purge_artifacts(dirs, midscene_ids)


# ------------------------------------------------------------- 重跑失败用例


async def _rerun_failed(
    db,
    user,
    task: TestTask,
    case_ids: list[uuid.UUID],
    *,
    unresolved: int,
    parent_batch_id: uuid.UUID | None,
    environment_name: str | None,
) -> dict:
    if unresolved:
        raise HTTPException(
            409,
            f"有 {unresolved} 条失败结果无法归属到用例（历史数据或用例已删除），不能精确重跑",
        )
    if not case_ids:
        raise HTTPException(400, "没有可重跑的失败用例")
    available = set(
        (
            await db.execute(
                select(TaskCase.case_id)
                .join(TestCase, TestCase.id == TaskCase.case_id)
                .where(
                    TaskCase.task_id == task.id,
                    TaskCase.case_id.in_(case_ids),
                    TestCase.is_active.is_(True),
                )
            )
        ).scalars()
    )
    missing = set(case_ids) - available
    if missing:
        raise HTTPException(
            409, f"有 {len(missing)} 个失败用例已被移出任务或停用，不能重跑"
        )
    if await active_task_ids(db, [task.id]):
        raise HTTPException(409, "任务正在执行，请等当前批次结束再重跑")
    batch, runs = await spawn_runs(
        db,
        task,
        user,
        trigger="rerun",
        case_ids=sorted(available, key=str),
        parent_batch_id=parent_batch_id,
        environment_name=environment_name,
    )
    await db.commit()
    await trim_task_batches(db, task.id)
    return {
        "batch_id": str(batch.id),
        "run_ids": [str(run.id) for run in runs],
        "case_count": len(available),
        "parent_batch_id": str(parent_batch_id) if parent_batch_id else None,
    }


@router.post("/{batch_id}/rerun-failed")
async def rerun_batch_failed(
    batch_id: uuid.UUID, user: CurrentPerson, db: DbSession
) -> dict:
    batch = await db.get(RunBatch, batch_id)
    if batch is None:
        raise HTTPException(404, "执行记录不存在")
    await require_system_access(db, batch.system_id, user, "member")
    statuses = list(
        (await db.execute(select(Run.status).where(Run.batch_id == batch.id))).scalars()
    )
    if any(status in ACTIVE_RUN_STATUSES for status in statuses):
        raise HTTPException(409, "批次还没结束，不能重跑")
    if batch.task_id is None:
        raise HTTPException(400, "源任务已删除，无法重跑")
    task = await db.get(TestTask, batch.task_id)
    if task is None:
        raise HTTPException(400, "源任务已删除，无法重跑")
    case_ids, unresolved = await failed_case_ids(db, batch_id=batch.id)
    return await _rerun_failed(
        db,
        user,
        task,
        case_ids,
        unresolved=unresolved,
        parent_batch_id=batch.id,
        environment_name=batch.environment_name,
    )


# ------------------------------------------------------------- 任务级聚合报告


async def _batch_report_dir(db: DbSession, batch_id: uuid.UUID) -> Path | None:
    """聚合报告放在批次里某个 run 的工作目录下，按新到旧找第一个存在的。"""
    runs = list(
        (
            await db.execute(
                select(Run).where(Run.batch_id == batch_id).order_by(Run.created_at.desc())
            )
        ).scalars()
    )
    for run in runs:
        if not run.work_dir:
            continue
        work_dir = _resolve_data_path(run.work_dir)
        if work_dir is None:
            continue
        candidate = work_dir / "batch-report" / "markdown"
        if candidate.is_dir():
            return candidate
    return None


@router.get("/{batch_id}/report-structured")
async def get_batch_report_structured(
    batch_id: uuid.UUID, user: CurrentPerson, db: DbSession
) -> dict[str, object]:
    """任务级聚合报告：批次下所有 run 的报告合并成一份（用例 → 步骤 → 关键帧）。"""
    batch = await db.get(RunBatch, batch_id)
    if batch is None:
        raise HTTPException(404, "执行记录不存在")
    await require_system_access(db, batch.system_id, user)

    report_dir = await _batch_report_dir(db, batch_id)
    if report_dir is not None:
        json_path = report_dir / "report.json"
        try:
            data = json.loads(json_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = None
        if isinstance(data, dict) and data.get("version") == 2:
            return {"available": True, "data": data, "fallback_run_id": None}

    # 老批次没有聚合报告：只有单 run 时可以直接退回那份 run 的报告
    runs = list(
        (
            await db.execute(
                select(Run).where(Run.batch_id == batch_id).order_by(Run.created_at.desc())
            )
        ).scalars()
    )
    fallback = None
    if len(runs) == 1:
        report = _resolve_data_path(runs[0].report_html_path)
        if report is not None and report.exists():
            fallback = str(runs[0].id)
    return {"available": False, "data": None, "fallback_run_id": fallback}


@router.get("/{batch_id}/report-assets/{relative:path}")
async def serve_batch_report_asset(
    batch_id: uuid.UUID, relative: str, db: DbSession
) -> FileResponse:
    """聚合报告的截图等静态资源。

    访问控制和单 run 报告一致：路径里带批次 UUID（不可猜），不再单独做鉴权；
    只允许读 `batch-report/markdown/` 下面，`../` 一律拒绝。
    """
    batch = await db.get(RunBatch, batch_id)
    if batch is None:
        raise HTTPException(404, "执行记录不存在")
    report_dir = await _batch_report_dir(db, batch_id)
    if report_dir is None:
        raise HTTPException(404, "聚合报告不存在")

    root = report_dir.resolve()
    target = (root / relative).resolve()
    if not target.is_relative_to(root):
        raise HTTPException(403, "非法路径")
    if not target.is_file():
        raise HTTPException(404, "文件不存在")
    return FileResponse(target)

# --------------------------------------------------------------------- 报告签章


def _report_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def _active_signoff(db: DbSession, batch_id: uuid.UUID) -> BatchReportSignoff | None:
    return (
        await db.execute(
            select(BatchReportSignoff)
            .where(
                BatchReportSignoff.batch_id == batch_id,
                BatchReportSignoff.revoked_at.is_(None),
            )
            .order_by(BatchReportSignoff.signed_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def _can_write(db: DbSession, system_id: int, user: Person) -> bool:
    try:
        await require_system_access(db, system_id, user, "member")
    except HTTPException:
        return False
    return True


async def _signoff_state(
    db: DbSession, batch: RunBatch, user: Person
) -> BatchSignoffOut:
    report_dir = await _batch_report_dir(db, batch.id)
    report_path = report_dir / "report.json" if report_dir else None
    current_hash: str | None = None
    if report_path is not None and report_path.is_file():
        try:
            data = json.loads(report_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("version") == 2:
                current_hash = _report_hash(report_path)
        except (OSError, json.JSONDecodeError):
            current_hash = None

    signoff = await _active_signoff(db, batch.id)
    signer_name = None
    if signoff is not None and signoff.signed_by is not None:
        signer = await db.get(Person, signoff.signed_by)
        signer_name = signer.name if signer else None

    return BatchSignoffOut(
        signed=signoff is not None,
        stale=bool(signoff is not None and current_hash != signoff.report_hash),
        report_available=current_hash is not None,
        report_hash=current_hash,
        can_sign=await _can_write(db, batch.system_id, user),
        signoff=(
            BatchSignoffInfo(
                id=signoff.id,
                report_hash=signoff.report_hash,
                case_count=signoff.case_count,
                passed=signoff.passed,
                failed=signoff.failed,
                note=signoff.note,
                signed_at=signoff.signed_at,
                signed_by_name=signer_name,
            )
            if signoff is not None
            else None
        ),
    )


@router.get("/{batch_id}/report-signoff", response_model=BatchSignoffOut)
async def get_batch_report_signoff(
    batch_id: uuid.UUID, user: CurrentPerson, db: DbSession
) -> BatchSignoffOut:
    batch = await db.get(RunBatch, batch_id)
    if batch is None:
        raise HTTPException(404, "执行记录不存在")
    await require_system_access(db, batch.system_id, user)
    return await _signoff_state(db, batch, user)


@router.post("/{batch_id}/report-signoff", response_model=BatchSignoffOut)
async def sign_batch_report(
    batch_id: uuid.UUID, body: SignoffIn, user: CurrentPerson, db: DbSession
) -> BatchSignoffOut:
    """给某一条执行记录的聚合报告盖章。

    一次签名只作用于当前执行记录；同一条任务的其他执行记录必须单独签。
    签的是报告文件的 sha256，报告一变旧章自动失效。
    """
    batch = await db.get(RunBatch, batch_id)
    if batch is None:
        raise HTTPException(404, "执行记录不存在")
    await require_system_access(db, batch.system_id, user, "member")

    report_dir = await _batch_report_dir(db, batch_id)
    report_path = report_dir / "report.json" if report_dir else None
    if report_path is None or not report_path.is_file():
        raise HTTPException(409, "聚合报告尚未生成，暂时不能签章")
    try:
        data = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(409, "聚合报告无法读取，暂时不能签章") from exc
    if not isinstance(data, dict) or data.get("version") != 2:
        raise HTTPException(409, "聚合报告版本不支持，暂时不能签章")

    stats = data.get("stats") or {}
    now = datetime.now(UTC)
    # 一条执行记录只保留一个有效签章；旧记录保留作为历史
    await db.execute(
        update(BatchReportSignoff)
        .where(
            BatchReportSignoff.batch_id == batch_id,
            BatchReportSignoff.revoked_at.is_(None),
        )
        .values(revoked_at=now, revoked_by=user.id)
    )
    db.add(
        BatchReportSignoff(
            batch_id=batch_id,
            report_hash=_report_hash(report_path),
            case_count=int(stats.get("cases") or 0),
            passed=int(stats.get("passed") or 0),
            failed=int(stats.get("failed") or 0),
            note=body.note,
            signed_by=user.id,
        )
    )
    await db.commit()
    return await _signoff_state(db, batch, user)


@router.post("/{batch_id}/report-signoff/revoke", response_model=BatchSignoffOut)
async def revoke_batch_report_signoff(
    batch_id: uuid.UUID, user: CurrentPerson, db: DbSession
) -> BatchSignoffOut:
    batch = await db.get(RunBatch, batch_id)
    if batch is None:
        raise HTTPException(404, "执行记录不存在")
    await require_system_access(db, batch.system_id, user, "member")
    now = datetime.now(UTC)
    await db.execute(
        update(BatchReportSignoff)
        .where(
            BatchReportSignoff.batch_id == batch_id,
            BatchReportSignoff.revoked_at.is_(None),
        )
        .values(revoked_at=now, revoked_by=user.id)
    )
    await db.commit()
    return await _signoff_state(db, batch, user)
