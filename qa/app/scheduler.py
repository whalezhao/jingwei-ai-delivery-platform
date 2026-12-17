"""任务定时回归。

调度循环放在 API 进程里：认领用行锁 + 条件推进 next_run_at，即使多个 API 副本
同时轮询也只会有一个真正触发。错过的时点不补跑，下一次从当前时间重新算。
"""

import asyncio
import logging
import uuid
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from croniter import croniter
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .api.task_common import spawn_runs, trim_task_batches
from .config import get_settings
from .db import SessionLocal
from .models import RunBatch, TaskSchedule, TestTask
from .webhook import enqueue

log = logging.getLogger("scheduler")

# 任务处于这些状态说明上一次还没跑完，本轮跳过（不排队堆积）
BUSY_TASK_STATUSES = {"queued", "running"}
BUSY_BATCH_TRIGGERS = ("schedule", "manual", "regression", "rerun", "requirement", "ci")


def validate_schedule(cron: str, timezone: str) -> tuple[str, str]:
    cron = (cron or "").strip()
    timezone = (timezone or "").strip() or "Asia/Shanghai"
    if len(cron.split()) != 5:
        raise ValueError("cron 需要 5 段：分 时 日 月 周")
    if not croniter.is_valid(cron):
        raise ValueError("cron 表达式不合法")
    try:
        ZoneInfo(timezone)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"时区不存在：{timezone}") from exc
    return cron, timezone


def compute_next_run(cron: str, timezone: str, base: datetime | None = None) -> datetime:
    tz = ZoneInfo(timezone)
    local = (base or datetime.now(UTC)).astimezone(tz)
    nxt = croniter(cron, local).get_next(datetime)
    if nxt.tzinfo is None:
        nxt = nxt.replace(tzinfo=tz)
    return nxt.astimezone(UTC)


async def _claim_due(db: AsyncSession, limit: int = 20) -> list[uuid.UUID]:
    """认领到点的计划：先按当前 cron 推进 next_run_at，再返回 id。

    先推进再执行，保证同一条计划不会被两个副本各跑一遍。
    """
    now = datetime.now(UTC)
    rows = list(
        (
            await db.execute(
                select(TaskSchedule)
                .where(
                    TaskSchedule.enabled.is_(True),
                    TaskSchedule.next_run_at.is_not(None),
                    TaskSchedule.next_run_at <= now,
                )
                .order_by(TaskSchedule.next_run_at)
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
        ).scalars()
    )
    claimed: list[uuid.UUID] = []
    for row in rows:
        try:
            row.next_run_at = compute_next_run(row.cron, row.timezone, base=now)
        except Exception:  # cron 坏了就别再触发，等人工改
            log.exception("计划 %s 的 cron 无法解析，已停用", row.id)
            row.enabled = False
            row.next_run_at = None
        claimed.append(row.id)
    await db.commit()
    return claimed


async def _dispatch(schedule_id: uuid.UUID) -> None:
    async with SessionLocal() as db:
        schedule = await db.get(TaskSchedule, schedule_id)
        if schedule is None:
            return
        task = await db.get(TestTask, schedule.task_id)
        now = datetime.now(UTC)
        schedule.last_run_at = now
        if task is None:
            schedule.last_status = "failed"
            schedule.last_error = "任务已被删除"
            await db.commit()
            return
        if task.status in BUSY_TASK_STATUSES or await _has_active_batch(db, task.id):
            schedule.last_status = "skipped_overlap"
            schedule.overlap_skipped = True
            schedule.last_error = None
            await db.commit()
            return
        try:
            batch, _runs = await spawn_runs(db, task, trigger="schedule")
            schedule.last_status = "queued"
            schedule.last_batch_id = batch.id
            schedule.last_error = None
            schedule.overlap_skipped = False
            await db.commit()
            try:
                await trim_task_batches(db, task.id)
            except Exception:  # 裁剪是清理动作，失败不能把已入队的计划标成失败
                await db.rollback()
                log.exception("任务 %s 的批次裁剪失败", task.id)
        except Exception as exc:  # noqa: BLE001 - 失败要落到计划上并通知
            await db.rollback()
            schedule.last_status = "failed"
            schedule.last_error = str(exc)[:500]
            await db.commit()
            await enqueue(
                db,
                system_id=task.system_id,
                event="schedule.failed",
                ref_id=task.id,
                payload={"task_name": task.name, "error": str(exc)[:500]},
            )
            await db.commit()


async def _has_active_batch(db: AsyncSession, task_id: uuid.UUID) -> bool:
    return (
        await db.execute(
            select(RunBatch.id)
            .where(
                RunBatch.task_id == task_id,
                RunBatch.trigger.in_(BUSY_BATCH_TRIGGERS),
                RunBatch.completed_notified_at.is_(None),
            )
            .limit(1)
        )
    ).first() is not None


async def run_due_schedules() -> int:
    async with SessionLocal() as db:
        claimed = await _claim_due(db)
    for schedule_id in claimed:
        try:
            await _dispatch(schedule_id)
        except Exception:  # 单条失败不影响其余计划
            log.exception("计划 %s 派发失败", schedule_id)
    return len(claimed)


async def scheduler_loop() -> None:
    interval = max(5, int(get_settings().scheduler_poll_seconds))
    while True:
        try:
            await run_due_schedules()
        except Exception:  # 后台协程不能因单次失败退出
            log.exception("调度循环异常")
        await asyncio.sleep(interval)