"""runner 任务租约：识别「节点心跳在线，但任务早已没有任何动静」的僵死任务。

任务结果回调丢失（瞬时网络/DNS 故障、runner 未上报成功）时，任务会永远停在
claimed/running。死节点由 requeue_dead_nodes 按节点心跳兜底，但活节点的这类
任务没人管——这里用内存租约做兜底发现：

- runner 认领任务时登记租约；执行期间 runner 每秒轮询 /state，每次轮询以及
  事件上报都会续约（进程崩溃后自然停止续约）。
- 周期扫描：节点心跳在线且租约超过 TTL 未续约 → 按失败走 _apply_result 收尾
  （与 runner 上报失败完全一致的收尾：通知/自动重试策略保持现状）。
- 节点心跳已离线的任务不在这里处理，仍由 requeue_dead_nodes 放回队列。
- 租约只在内存里：api 重启后存量任务第一次扫描只登记宽限起点，不立即判死，
  避免重启瞬间误伤正在合法执行的长任务。
"""

from __future__ import annotations

import datetime
import logging
import os
import time

from datetime import timezone

from sqlalchemy import select

from .db import sessionmaker
from .models import RunnerNode, RunnerTask, utcnow

log = logging.getLogger("vega.lease")

# 默认 TTL（秒）：runner 每秒续约，30 分钟无续约基本可确定任务已失去跟踪
TASK_LEASE_TTL_DEFAULT_S = 1800.0
# 节点心跳在这么久以内视为在线（与 requeue_dead_nodes 的 dead_minutes 对齐）
NODE_ALIVE_MINUTES = 3
STALE_TASK_ERROR = "任务租约超时：runner 长时间未续约或上报结果，任务判为僵死（平台兜底收尾）"

_leases: dict[int, float] = {}


def lease_ttl_seconds() -> float:
    raw = os.environ.get("VEGA_TASK_LEASE_TTL_SECONDS", "").strip()
    try:
        value = float(raw)
    except ValueError:
        return TASK_LEASE_TTL_DEFAULT_S
    return value if value > 0 else TASK_LEASE_TTL_DEFAULT_S


def touch(task_id: int, now: float | None = None) -> None:
    """续约任务租约（认领、状态轮询、事件上报时调用）。"""
    _leases[task_id] = time.monotonic() if now is None else now


def get(task_id: int) -> float | None:
    return _leases.get(task_id)


def forget(task_id: int) -> None:
    _leases.pop(task_id, None)


def reset() -> None:
    """清空全部租约（测试隔离用）。"""
    _leases.clear()


def prune(active: set[int]) -> None:
    for tid in list(_leases):
        if tid not in active:
            _leases.pop(tid, None)


async def sweep_stale_tasks(ttl_s: float | None = None, *, now: float | None = None) -> int:
    """把节点在线但租约超时的 claimed/running 任务按失败收尾，返回收尾条数。"""
    from .routers.runner_api import _apply_result
    from .schemas import TaskResultIn

    ttl = lease_ttl_seconds() if ttl_s is None else ttl_s
    mono = time.monotonic() if now is None else now
    async with sessionmaker()() as db:
        rows = list(
            (
                await db.scalars(
                    select(RunnerTask).where(
                        RunnerTask.status.in_(("claimed", "running")),
                        RunnerTask.runner_id.is_not(None),
                    )
                )
            ).all()
        )
        if not rows:
            prune(set())
            return 0
        node_ids = {t.runner_id for t in rows}
        nodes = {
            n.id: n for n in (await db.scalars(select(RunnerNode).where(RunnerNode.id.in_(node_ids)))).all()
        }
        alive_cutoff = utcnow() - datetime.timedelta(minutes=NODE_ALIVE_MINUTES)
        active: set[int] = set()
        finalized = 0
        body = TaskResultIn(status="failed", error=STALE_TASK_ERROR)
        for task in rows:
            node = nodes.get(task.runner_id)
            heartbeat = node.last_heartbeat if node else None
            if heartbeat is not None and heartbeat.tzinfo is None:
                heartbeat = heartbeat.replace(tzinfo=timezone.utc)
            if not node or heartbeat is None or heartbeat < alive_cutoff:
                # 死节点：交给 requeue_dead_nodes 回队，不在这里判失败
                continue
            active.add(task.id)
            last = _leases.get(task.id)
            if last is None:
                # api 重启后的存量任务：首次扫描只登记宽限起点
                _leases[task.id] = mono
                continue
            if mono - last < ttl:
                continue
            payload = task.payload or {}
            if task.type == "dev_task" and not task.dev_task_id:
                dev_id = payload.get("dev_task_id")
                if dev_id:
                    task.dev_task_id = int(dev_id)
            task.status = "failed"
            task.error = STALE_TASK_ERROR
            task.finished_at = utcnow()
            await _apply_result(db, task, body)
            _leases.pop(task.id, None)
            active.discard(task.id)
            finalized += 1
            log.warning(
                "stale task %s (%s) lease expired after %.0fs; finalized as failed",
                task.id, task.type, mono - last,
            )
        await db.commit()
        prune(active)
    if finalized:
        log.warning("stale task lease sweep finalized %d task(s) as failed (ttl=%.0fs)", finalized, ttl)
    return finalized
