"""CI 触发与门禁查询。

Vega 适配：不引入 aster 的团队 API Token（那属于它自己的身份体系），改用 vega 既有的
共享服务密钥 —— 与部署触发同一个口径：请求头 `X-Vega-Service` 对比
`settings.qa_service_token`，未配置即拒绝。CI 是机器调用，不冒充个人身份。
"""

import hmac
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, status
from sqlalchemy import func, select

from ..config import get_settings
from ..deps import CurrentPerson, DbSession
from ..models import RunBatch, TaskCase, TestCase, TestTask
from ..quality_gate import evaluate_gate
from ..schemas import CiBatchOut, CiRunOut, GateConfigIn, GateOut
from .batches import _run_aggregates, derive_status
from .task_common import active_task_ids, require_task, spawn_runs, trim_task_batches

router = APIRouter(tags=["ci"])


async def ci_context(
    db: DbSession,
    x_vega_service: str = Header(default="", alias="X-Vega-Service"),
) -> dict:
    expected = get_settings().qa_service_token
    if not expected or not hmac.compare_digest(x_vega_service, expected):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "服务鉴权失败")
    return {"service": True}


CiCtx = Annotated[dict, Depends(ci_context)]


async def _task_or_404(db, task_id: uuid.UUID) -> TestTask:
    task = await db.get(TestTask, task_id)
    if task is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "任务不存在")
    return task


@router.post("/api/ci/tasks/{task_id}/run", response_model=CiRunOut)
async def ci_run(task_id: uuid.UUID, _ctx: CiCtx, db: DbSession) -> CiRunOut:
    task = await _task_or_404(db, task_id)
    if await active_task_ids(db, [task.id]):
        raise HTTPException(status.HTTP_409_CONFLICT, "任务正在执行，请稍后重试")
    batch, runs = await spawn_runs(
        db, task, None, trigger="ci", created_by_id=task.created_by
    )
    await db.commit()
    gate = await evaluate_gate(db, batch, task)
    # 门禁结论落快照：CI 侧随后的查询不必再重算，也留住了「当时是怎么判的」
    batch.gate_status = gate["status"]
    batch.gate_detail = gate
    await db.commit()
    await trim_task_batches(db, task.id)
    case_count = int(
        (
            await db.execute(
                select(func.count())
                .select_from(TaskCase)
                .join(TestCase, TestCase.id == TaskCase.case_id)
                .where(TaskCase.task_id == task.id, TestCase.is_active.is_(True))
            )
        ).scalar()
        or 0
    )
    return CiRunOut(
        batch_id=batch.id,
        run_ids=[run.id for run in runs],
        case_count=case_count,
        gate=GateOut(**gate),
    )


@router.post("/api/ci/tasks/{task_id}/preflight")
async def ci_preflight(task_id: uuid.UUID, _ctx: CiCtx, db: DbSession) -> dict:
    task = await _task_or_404(db, task_id)
    from ..preflight import run_preflight

    return await run_preflight(db, task)


@router.get("/api/ci/batches/{batch_id}", response_model=CiBatchOut)
async def ci_batch(batch_id: uuid.UUID, _ctx: CiCtx, db: DbSession) -> CiBatchOut:
    batch = await db.get(RunBatch, batch_id)
    if batch is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "批次不存在")
    aggregate = (await _run_aggregates(db, [batch.id])).get(batch.id)
    if aggregate is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "批次下没有执行记录")
    real_failed = aggregate["failed"] - aggregate["excluded_failed"]
    batch_status = derive_status(
        aggregate["statuses"], real_failed, aggregate["excluded_runs"]
    )
    task = await db.get(TestTask, batch.task_id) if batch.task_id else None
    gate = batch.gate_detail or await evaluate_gate(db, batch, task)
    return CiBatchOut(
        id=batch.id,
        status=batch_status,
        running=batch_status == "running",
        total=aggregate["total"],
        passed=aggregate["passed"],
        failed=real_failed,
        excluded_runs=aggregate["excluded_runs"],
        environment_name=batch.environment_name,
        gate=GateOut(**gate),
    )


# ------------------------------------------------------- 门禁配置（人在页面上配）


@router.get("/api/tasks/{task_id}/gate", response_model=GateOut)
async def get_gate(task_id: uuid.UUID, person: CurrentPerson, db: DbSession) -> GateOut:
    task = await require_task(db, task_id, person)
    return GateOut(
        status="disabled" if not task.gate_enabled else "pending",
        passed=not task.gate_enabled,
        enabled=bool(task.gate_enabled),
        min_pass_rate=(
            float(task.gate_min_pass_rate) if task.gate_min_pass_rate is not None else None
        ),
        fail_on_p0=bool(task.gate_fail_on_p0),
        reasons=[],
    )


@router.put("/api/tasks/{task_id}/gate", response_model=GateOut)
async def set_gate(
    task_id: uuid.UUID, body: GateConfigIn, person: CurrentPerson, db: DbSession
) -> GateOut:
    task = await require_task(db, task_id, person, "edit")
    if body.enabled and body.min_pass_rate is None and not body.fail_on_p0:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "启用门禁至少要有一条判定条件：最低通过率或 P0 失败即拦截",
        )
    task.gate_enabled = body.enabled
    task.gate_min_pass_rate = body.min_pass_rate
    task.gate_fail_on_p0 = body.fail_on_p0
    await db.commit()
    return GateOut(
        status="disabled" if not body.enabled else "pending",
        passed=not body.enabled,
        enabled=body.enabled,
        min_pass_rate=body.min_pass_rate,
        fail_on_p0=body.fail_on_p0,
        reasons=[],
    )