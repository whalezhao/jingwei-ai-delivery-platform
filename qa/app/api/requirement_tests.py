"""需求维度的测试入口：发起、进度、历史。

手工入口：需求上线（online）后开放，管理员可强制提前发起。
部署触发的 internal 入口：允许 confirmed/online（Vega deploy 已保证全部任务合入）。
"""

import hmac
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Header, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from ..config import get_settings
from ..deps import CurrentPerson, DbSession, is_qa, require_system_access
from ..models import (
    Feature,
    Requirement,
    Run,
    RunBatch,
    TaskCase,
    TaskFeature,
    TestTask,
    WorkerHeartbeat,
)
from ..schemas import InternalRequirementRunIn, RequirementRunIn, RequirementTestSummaryOut
from ..taskstatus import ACTIVE_RUN_STATUSES
from .batches import _run_aggregates, derive_status
from .task_common import attach_features, spawn_runs, trim_task_batches


def manual_run_denied(requirement_status: str, is_admin: bool) -> bool:
    """手工发起测试门槛：非管理员仅 online（全部任务合入、部署成功且测试完成）。"""
    return requirement_status != "online" and not is_admin


def deploy_run_denied(requirement_status: str) -> bool:
    """部署触发的内部入口：confirmed/online 均可（Vega deploy 已校验全部任务合入）。"""
    return requirement_status not in ("confirmed", "online")

router = APIRouter(tags=["requirement-tests"])


async def _requirement_or_404(db, requirement_id: int) -> Requirement:
    requirement = await db.get(Requirement, requirement_id)
    if requirement is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "需求不存在")
    return requirement


async def _worker_online(db) -> bool:
    cutoff = datetime.now(UTC) - timedelta(seconds=get_settings().worker_stale_seconds)
    return (
        await db.execute(
            select(WorkerHeartbeat.id).where(WorkerHeartbeat.heartbeat_at >= cutoff)
        )
    ).first() is not None


async def _start_requirement_run(
    db,
    requirement: Requirement,
    *,
    environment_name: str | None,
    trigger: str,
    creator_id: int | None,
    deploy_event_id: int | None = None,
) -> dict:
    """需求 → 测试任务 → 批次/runs。人工发起与部署自动触发共用这一段。"""
    feature_ids = list(
        (
            await db.execute(
                select(Feature.id).where(
                    Feature.requirement_id == requirement.id,
                    Feature.system_id == requirement.system_id,
                )
            )
        ).scalars()
    )
    if not feature_ids:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "该需求还没有关联功能；请先在系统的「功能测试」里建功能并关联需求",
        )

    active = (
        await db.execute(
            select(Run.id)
            .join(TestTask, TestTask.id == Run.task_id)
            .where(
                TestTask.requirement_id == requirement.id,
                Run.status.in_(ACTIVE_RUN_STATUSES),
            )
            .limit(1)
        )
    ).first()
    if active is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "该需求已有测试在进行中")
    if not await _worker_online(db):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "测试 Worker 离线，任务会一直排队；请先启动 Worker"
        )

    environment_name = (environment_name or "").strip() or None
    task = TestTask(
        system_id=requirement.system_id,
        requirement_id=requirement.id,
        deploy_event_id=deploy_event_id,
        name=f"{requirement.code} {requirement.title}"[:128],
        type="requirement_test",
        environment_name=environment_name,
        case_selection_mode="snapshot",
        created_by=creator_id,
        status="draft",
    )
    db.add(task)
    await db.flush()
    case_count = await attach_features(db, task, feature_ids)
    if case_count == 0:
        await db.rollback()
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "关联功能下没有启用中的用例"
        )

    batch, runs = await spawn_runs(
        db,
        task,
        None,
        trigger=trigger,
        environment_name=environment_name,
        created_by_id=creator_id,
    )
    await db.commit()
    await trim_task_batches(db, task.id)
    return {
        "task_id": str(task.id),
        "batch_id": str(batch.id),
        "run_ids": [str(run.id) for run in runs],
        "case_count": case_count,
    }


@router.post("/api/requirements/{requirement_id}/run", status_code=201)
async def run_requirement_test(
    requirement_id: int,
    user: CurrentPerson,
    db: DbSession,
    body: RequirementRunIn | None = None,
) -> dict:
    requirement = await _requirement_or_404(db, requirement_id)
    await require_system_access(db, requirement.system_id, user)
    if manual_run_denied(requirement.status, user.is_admin):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "需求的所有开发任务尚未全部合入，暂不能发起测试",
        )
    # 发起 = 维护级动作；需求认领人可以发起自己的需求
    if not (user.is_admin or is_qa(user) or requirement.claimant_id == user.id):
        await require_system_access(db, requirement.system_id, user, "member")
    return await _start_requirement_run(
        db,
        requirement,
        environment_name=body.environment_name if body else None,
        trigger="requirement",
        creator_id=user.id,
    )


@router.post("/internal/requirements/{requirement_id}/run", status_code=201)
async def internal_run_requirement_test(
    requirement_id: int,
    body: InternalRequirementRunIn,
    db: DbSession,
    x_vega_service: str = Header(default=""),
) -> dict:
    """部署触发的内部入口：共享密钥鉴权，不冒充个人身份（发起人记需求认领人）。"""
    expected = get_settings().qa_service_token
    if not expected or not hmac.compare_digest(x_vega_service, expected):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "服务鉴权失败")
    requirement = await _requirement_or_404(db, requirement_id)
    if deploy_run_denied(requirement.status):
        raise HTTPException(status.HTTP_409_CONFLICT, "需求尚未定稿或已归档")
    exists = await db.scalar(
        select(TestTask.id).where(
            TestTask.deploy_event_id == body.deploy_event_id,
            TestTask.requirement_id == requirement_id,
        )
    )
    if exists:
        raise HTTPException(status.HTTP_409_CONFLICT, "该需求在此次部署下已发起过测试")
    try:
        return await _start_requirement_run(
            db,
            requirement,
            environment_name=body.environment_name,
            trigger="deployment",
            creator_id=requirement.claimant_id,
            deploy_event_id=body.deploy_event_id,
        )
    except IntegrityError as exc:  # 并发下唯一索引兜底
        await db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT, "该需求在此次部署下已发起过测试"
        ) from exc


async def _latest_batches(db, requirement_ids: list[int]) -> dict[int, RunBatch]:
    if not requirement_ids:
        return {}
    rows = (
        await db.execute(
            select(RunBatch, TestTask.requirement_id)
            .join(TestTask, TestTask.id == RunBatch.task_id)
            .where(TestTask.requirement_id.in_(requirement_ids))
            .distinct(TestTask.requirement_id)
            .order_by(TestTask.requirement_id, RunBatch.created_at.desc())
        )
    ).all()
    return {requirement_id: batch for batch, requirement_id in rows}


async def _task_case_counts(db, task_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
    if not task_ids:
        return {}
    rows = (
        await db.execute(
            select(TaskCase.task_id, func.count())
            .where(TaskCase.task_id.in_(task_ids))
            .group_by(TaskCase.task_id)
        )
    ).all()
    return {task_id: int(count) for task_id, count in rows}


def _summary(
    requirement_id: int,
    batch: RunBatch | None,
    agg: dict,
    case_count: int,
) -> RequirementTestSummaryOut:
    if batch is None:
        return RequirementTestSummaryOut(requirement_id=requirement_id)
    statuses = agg.get("statuses", [])
    status_value = derive_status(
        statuses,
        real_failed=agg.get("failed", 0) - agg.get("excluded_failed", 0),
        excluded_runs=agg.get("excluded_runs", 0),
    )
    total = max(int(agg.get("total", 0)), case_count)
    passed = int(agg.get("passed", 0))
    failed = int(agg.get("failed", 0))
    remaining = max(0, total - passed - failed)
    running = remaining if any(s in ACTIVE_RUN_STATUSES for s in statuses) else 0
    return RequirementTestSummaryOut(
        requirement_id=requirement_id,
        status=status_value,
        task_id=batch.task_id,
        batch_id=batch.id,
        total=total,
        passed=passed,
        failed=failed,
        running=running,
        not_run=0 if running else remaining,
        pass_rate=(passed / (passed + failed)) if passed + failed else None,
        started_at=agg.get("started_at"),
        ended_at=agg.get("ended_at"),
        updated_at=batch.created_at,
    )


@router.get(
    "/api/requirements/{requirement_id}/test-summary",
    response_model=RequirementTestSummaryOut,
)
async def requirement_test_summary(
    requirement_id: int, user: CurrentPerson, db: DbSession
) -> RequirementTestSummaryOut:
    requirement = await _requirement_or_404(db, requirement_id)
    await require_system_access(db, requirement.system_id, user)
    batch = (await _latest_batches(db, [requirement_id])).get(requirement_id)
    if batch is None:
        return RequirementTestSummaryOut(requirement_id=requirement_id)
    agg = (await _run_aggregates(db, [batch.id])).get(batch.id, {})
    counts = await _task_case_counts(db, [batch.task_id] if batch.task_id else [])
    return _summary(requirement_id, batch, agg, counts.get(batch.task_id, 0))


@router.get("/api/requirement-test-summaries")
async def requirement_test_summaries(
    user: CurrentPerson,
    db: DbSession,
    ids: str = Query(default=""),
) -> list[RequirementTestSummaryOut]:
    """需求列表批量查状态；一次取一页，避免逐行请求。"""
    requirement_ids = sorted(
        {int(item) for item in ids.split(",") if item.strip().isdigit()}
    )
    if not requirement_ids:
        return []
    rows = list(
        (
            await db.execute(
                select(Requirement.id, Requirement.system_id).where(
                    Requirement.id.in_(requirement_ids)
                )
            )
        ).all()
    )
    # 查看权限与需求列表一致：任意登录用户；只返回存在的需求
    for system_id in {row[1] for row in rows}:
        await require_system_access(db, system_id, user)
    existing_ids = [row[0] for row in rows]
    batches = await _latest_batches(db, existing_ids)
    aggregates = await _run_aggregates(db, [b.id for b in batches.values()])
    counts = await _task_case_counts(
        db, [b.task_id for b in batches.values() if b.task_id]
    )
    return [
        _summary(
            requirement_id,
            batches.get(requirement_id),
            aggregates.get(batches[requirement_id].id, {})
            if requirement_id in batches
            else {},
            counts.get(batches[requirement_id].task_id, 0)
            if requirement_id in batches and batches[requirement_id].task_id
            else 0,
        )
        for requirement_id in existing_ids
    ]


@router.get("/api/requirements/{requirement_id}/tests")
async def requirement_tests(
    requirement_id: int,
    user: CurrentPerson,
    db: DbSession,
) -> list[dict]:
    """该需求关联的执行记录（run 维度，新到旧，返回全部）。

    需求关联的是「功能」，测试往往从系统的执行记录页发起，任务的 requirement_id
    是空的；因此按功能反查，兼容直接在需求上发起的那部分任务。
    """
    requirement = await _requirement_or_404(db, requirement_id)
    await require_system_access(db, requirement.system_id, user)
    feature_task_ids = select(TaskFeature.task_id).join(
        Feature, Feature.id == TaskFeature.feature_id
    ).where(Feature.requirement_id == requirement_id)
    rows = (
        await db.execute(
            select(Run, RunBatch)
            .join(RunBatch, RunBatch.id == Run.batch_id)
            .join(TestTask, TestTask.id == Run.task_id)
            .where(
                or_(
                    TestTask.requirement_id == requirement_id,
                    Run.task_id.in_(feature_task_ids),
                )
            )
            .order_by(Run.created_at.desc())
        )
    ).all()
    return [
        {
            "run_id": str(run.id),
            "batch_id": str(run.batch_id),
            "task_id": str(run.task_id),
            "name": batch.name,
            "trigger": batch.trigger,
            "environment_name": run.environment_name,
            "status": run.status,
            "total": run.total,
            "passed": run.passed,
            "failed": run.failed,
            "created_at": run.created_at.isoformat() if run.created_at else None,
            "started_at": run.started_at.isoformat() if run.started_at else None,
            "ended_at": run.ended_at.isoformat() if run.ended_at else None,
        }
        for run, batch in rows
    ]