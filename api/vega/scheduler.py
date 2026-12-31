"""APScheduler 定时任务。测试与本地调试用 VEGA_DISABLE_SCHEDULER=1 关闭。"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import select

from .db import sessionmaker
from .autoflow import mr_autoflow_sweep
from .jobs import (
    _group_tech_leads,
    blocked_mr_digest,
    daily_commit_stats,
    deploy_poll,
    dev_pending_timeout_alert,
    dispatch_pending_tasks,
    merge_poll,
    mr_review_backfill,
    scan_projects,
    sync_members_and_match,
)
from .notify import notify
from .reports import build_code_report, report_range
from .models import DevGroup
from .terminal import poll_requirements
from .queue import requeue_dead_nodes

log = logging.getLogger(__name__)
scheduler = AsyncIOScheduler(timezone="Asia/Shanghai")

_DIGEST_TZ = ZoneInfo("Asia/Shanghai")
_DIGEST_RETRY_INTERVAL = timedelta(minutes=15)
_DIGEST_RETRY_LAST = time(11, 0)
# shortcut: 幂等状态只在进程内，重启后会丢；单实例部署够用，多实例需落库
_digest_done: dict[date, set[int]] = {}


def _digest_now() -> datetime:
    return datetime.now(_DIGEST_TZ)


async def _groups() -> list[DevGroup]:
    async with sessionmaker()() as s:
        return list((await s.scalars(select(DevGroup).where(DevGroup.scan_enabled.is_(True)))).all())


async def _job_scan_and_sync() -> None:
    for group in await _groups():
        async with sessionmaker()() as s:
            g = await s.get(DevGroup, group.id)
            try:
                log.info("scan %s: %s", g.name, await scan_projects(s, g))
                log.info("sync %s: %s", g.name, await sync_members_and_match(s, g))
            except Exception:  # noqa: BLE001 单组失败不拖垮其他组
                log.exception("scan/sync failed for %s", g.name)


async def _job_daily_stats() -> None:
    for group in await _groups():
        async with sessionmaker()() as s:
            g = await s.get(DevGroup, group.id)
            try:
                log.info("daily_stats %s: %s", g.name, await daily_commit_stats(s, g))
            except Exception:  # noqa: BLE001
                log.exception("daily_stats failed for %s", g.name)


async def _job_code_report(kind: str) -> None:
    """周报/月报：只读已落库的数据，不再回拉 GitLab。"""
    for group in await _groups():
        async with sessionmaker()() as s:
            g = await s.get(DevGroup, group.id)
            try:
                start, end = report_range(kind)
                text = await build_code_report(s, g, start, end, kind)
                await notify(
                    s, g, text, reason=f"code_report_{kind}", mention=await _group_tech_leads(s, g)
                )
            except Exception:  # noqa: BLE001 单组失败不拖垮其他组
                log.exception("code_report %s failed for %s", kind, g.name)


async def _job_blocked_digest() -> None:
    """每天 09:00：每个研发组一条「待你处理」汇总；失败组当日上午每 15 分钟重试到 11:00。"""
    today = _digest_now().date()
    for day in list(_digest_done):
        if day != today:
            del _digest_done[day]
    done = _digest_done.setdefault(today, set())
    failed: list[int] = []
    for group in await _groups():
        if group.id in done:
            continue
        async with sessionmaker()() as s:
            g = await s.get(DevGroup, group.id)
            try:
                res = await blocked_mr_digest(s, g)
            except Exception:  # noqa: BLE001
                log.exception("blocked_mr_digest failed for %s", g.name)
                failed.append(g.id)
                continue
            if isinstance(res, dict) and res.get("error"):
                log.warning("blocked_mr_digest %s failed: %s", g.name, res)
                failed.append(g.id)
            else:
                log.info("blocked_mr_digest %s: %s", g.name, res)
                done.add(g.id)
    if not failed:
        return
    next_run = _digest_now() + _DIGEST_RETRY_INTERVAL
    if next_run.time() > _DIGEST_RETRY_LAST:
        log.warning("blocked_mr_digest retry window closed; failed groups=%s", failed)
        return
    log.info("blocked_mr_digest retry scheduled at %s for groups=%s", next_run, failed)
    scheduler.add_job(
        _job_blocked_digest,
        "date",
        run_date=next_run,
        id="blocked_mr_digest_retry",
        replace_existing=True,
        max_instances=1,
    )


async def _job_merge_poll() -> None:
    async with sessionmaker()() as s:
        try:
            await merge_poll(s)
        except Exception:  # noqa: BLE001
            log.exception("merge_poll failed")


async def _job_deploy_poll() -> None:
    async with sessionmaker()() as s:
        try:
            log.info("deploy_poll %s", await deploy_poll(s))
        except Exception:  # noqa: BLE001
            log.exception("deploy_poll failed")


async def _job_terminal_poll() -> None:
    async with sessionmaker()() as s:
        try:
            log.info("terminal_poll %s", await poll_requirements(s))
        except Exception:  # noqa: BLE001
            log.exception("terminal_poll failed")


async def _job_requeue_dead() -> None:
    try:
        n = await requeue_dead_nodes()
        if n:
            log.info("requeued %s tasks from dead runner nodes", n)
    except Exception:  # noqa: BLE001
        log.exception("requeue_dead_nodes failed")


async def _job_stale_task_lease() -> None:
    from .lease import sweep_stale_tasks

    try:
        n = await sweep_stale_tasks()
        if n:
            log.info("stale task lease sweep finalized %s task(s)", n)
    except Exception:  # noqa: BLE001
        log.exception("sweep_stale_tasks failed")


async def _job_dispatch_pending() -> None:
    async with sessionmaker()() as s:
        try:
            await dispatch_pending_tasks(s)
        except Exception:  # noqa: BLE001
            log.exception("dispatch_pending failed")


async def _job_dev_pending_timeout() -> None:
    async with sessionmaker()() as s:
        try:
            log.info("dev_pending_timeout_alert %s", await dev_pending_timeout_alert(s))
        except Exception:  # noqa: BLE001
            log.exception("dev_pending_timeout_alert failed")


async def _job_mr_review_backfill() -> None:
    async with sessionmaker()() as s:
        try:
            log.info("mr_review_backfill %s", await mr_review_backfill(s))
        except Exception:  # noqa: BLE001
            log.exception("mr_review_backfill failed")


async def _job_mr_autoflow() -> None:
    for group in await _groups():
        async with sessionmaker()() as s:
            g = await s.get(DevGroup, group.id)
            try:
                log.info("mr_autoflow %s: %s", g.name, await mr_autoflow_sweep(s, g))
            except Exception:  # noqa: BLE001
                log.exception("mr_autoflow failed for %s", g.name)


async def _job_egm_drift() -> None:
    from .routers.systems import egm_drift_sweep

    async with sessionmaker()() as s:
        try:
            n = await egm_drift_sweep(s)
            log.info("egm_drift queued %s project(s)", n)
        except Exception:  # noqa: BLE001
            log.exception("egm_drift failed")


async def _job_preview_idle_sweep() -> None:
    from .fine_tune import preview_idle_sweep

    async with sessionmaker()() as s:
        try:
            n = await preview_idle_sweep(s)
            if n:
                log.info("preview_idle_sweep stopped %s preview(s)", n)
        except Exception:  # noqa: BLE001
            log.exception("preview_idle_sweep failed")


async def _job_backup_db() -> None:
    try:
        from .db import backup_sqlite_db

        path = await backup_sqlite_db()
        if path:
            log.info("db backed up to %s", path)
    except Exception:  # noqa: BLE001
        log.exception("backup_sqlite_db failed")


def start_scheduler() -> None:
    scheduler.add_job(_job_scan_and_sync, "interval", minutes=30, id="scan_and_sync", max_instances=1)
    scheduler.add_job(_job_daily_stats, "cron", hour=9, minute=5, id="daily_stats", max_instances=1)
    scheduler.add_job(
        _job_code_report, "cron", day_of_week="mon", hour=9, minute=10, args=["weekly"], id="weekly_stats", max_instances=1
    )
    scheduler.add_job(
        _job_code_report, "cron", day=1, hour=9, minute=15, args=["monthly"], id="monthly_stats", max_instances=1
    )
    scheduler.add_job(
        _job_egm_drift, "cron", day_of_week="mon", hour=9, minute=17, id="egm_drift", max_instances=1
    )
    scheduler.add_job(_job_backup_db, "cron", hour=3, minute=17, id="backup_db", max_instances=1)
    scheduler.add_job(
        _job_blocked_digest,
        "cron",
        hour=9,
        minute=0,
        id="blocked_mr_digest",
        max_instances=1,
    )
    scheduler.add_job(_job_merge_poll, "interval", minutes=10, id="merge_poll", max_instances=1)
    scheduler.add_job(_job_mr_review_backfill, "interval", minutes=10, id="mr_review_backfill", max_instances=1)
    scheduler.add_job(_job_deploy_poll, "interval", minutes=10, id="deploy_poll", max_instances=1)
    scheduler.add_job(_job_terminal_poll, "interval", minutes=2, id="terminal_poll", max_instances=1)
    scheduler.add_job(_job_mr_autoflow, "interval", minutes=5, id="mr_autoflow", max_instances=1)
    scheduler.add_job(_job_requeue_dead, "interval", minutes=1, id="requeue_dead", max_instances=1)
    scheduler.add_job(
        _job_stale_task_lease, "interval", minutes=1, id="stale_task_lease", max_instances=1
    )
    scheduler.add_job(
        _job_dispatch_pending, "interval", minutes=2, id="dispatch_pending", max_instances=1
    )
    scheduler.add_job(
        _job_dev_pending_timeout,
        "interval",
        minutes=5,
        id="dev_pending_timeout",
        max_instances=1,
    )
    scheduler.add_job(
        _job_preview_idle_sweep,
        "interval",
        minutes=1,
        id="preview_idle_sweep",
        max_instances=1,
    )
    scheduler.start()
    log.info("scheduler started")


async def stop_scheduler() -> None:
    scheduler.shutdown(wait=False)
    await asyncio.sleep(0)
