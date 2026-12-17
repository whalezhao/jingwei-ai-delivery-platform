"""批次收尾：所有把 run 落进终态的路径共用这一处。

批次状态是**现算的、不落库**，所以「批次完成」这个时刻没有别的地方能判定。
任何把 run 落进终态的地方（worker 正常收尾、取消排队中的 run、异常兜底、失联回收）
都必须调用 finalize_batch；漏掉任何一条，RunBatch.completed_notified_at 会一直是
NULL，scheduler._has_active_batch 就永远认为这个任务还有批次在跑，定时回归停摆。

幂等靠 completed_notified_at 的条件更新认领：最后两个 run 可能同时看到「全部终态」，
只有一个能把 NULL 写成时间戳，另一个 rowcount=0 直接退出。
"""

import asyncio
import json
import logging
import uuid
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select, update

from .config import get_settings
from .db import SessionLocal
from .models import Run, RunBatch, System
from .taskstatus import ACTIVE_RUN_STATUSES

log = logging.getLogger("worker")


async def finalize_batch(db, batch_id: uuid.UUID | None) -> bool:
    """本次 run 收尾后，如果它所属批次的所有 run 都进终态了，就收尾一次批次。

    返回 True 表示本次调用认领了批次收尾（completed_notified_at 由 NULL 写成时间戳）。
    """
    if batch_id is None:
        return False
    statuses = list(
        (await db.execute(select(Run.status).where(Run.batch_id == batch_id))).scalars()
    )
    if any(s in ACTIVE_RUN_STATUSES for s in statuses):
        return False

    claimed = await db.execute(
        update(RunBatch)
        .where(
            RunBatch.id == batch_id,
            RunBatch.completed_notified_at.is_(None),
        )
        .values(completed_notified_at=datetime.now(UTC))
    )
    if claimed.rowcount == 0:
        return False

    # AI 评估入队（不在这里调模型 —— worker 要赶紧去跑下一个任务）
    from .ai_review import enqueue_batch_check

    await enqueue_batch_check(db, batch_id)
    # 先把 AI 排队的写入落库，再做聚合报告 —— 报告合并要读各 run 的产物，
    # 失败了也只影响展示层，不能回滚前面已经完成的入队
    await db.commit()
    # 结果通知：发失败只留日志，不能让批次收尾（聚合报告）跟着失败
    from .notify import notify_batch_finished

    try:
        await notify_batch_finished(db, await db.get(RunBatch, batch_id))
    except Exception:
        await db.rollback()
        log.exception("测试结果通知失败（不影响本次执行）")
    try:
        await merge_batch_report(batch_id)
    except Exception:
        # 聚合报告是展示层增强，任何异常都不能让批次收尾逻辑整体失败
        log.exception("批次聚合报告生成失败（不影响执行结果）")
    return True


def report_json_is_v2(path: Path) -> bool:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return isinstance(data, dict) and data.get("version") == 2


async def merge_batch_report(batch_id: uuid.UUID) -> None:
    """批次收尾后，把这次执行下所有 run 的报告合并成一份任务级聚合报告。

    产物写在第一个 run 的工作目录下（`<work_dir>/batch-report/`），这样已有的
    保留策略和任务删除都会连带清掉它，不需要再维护一套生命周期。
    """
    runner_root = get_settings().runner_path
    script = runner_root / "scripts" / "merge-reports.mjs"
    if not script.exists():
        return

    async with SessionLocal() as db:
        rows = (
            await db.execute(
                select(Run, System.name)
                .outerjoin(System, System.id == Run.system_id)
                .where(Run.batch_id == batch_id)
                .order_by(Run.created_at)
            )
        ).all()

    manifest: list[dict] = []
    host_dir: Path | None = None
    for run, system_name in rows:
        if not run.report_html_path:
            continue
        report = Path(run.report_html_path)
        if not report.exists():
            continue
        manifest.append(
            {
                "runId": str(run.id),
                "projectName": system_name or "",
                "status": run.status,
                "startedAt": run.started_at.isoformat() if run.started_at else None,
                "durationMs": run.duration_ms,
                "shardIndex": run.shard_index,
                "shardCount": run.shard_count,
                "htmlPath": str(report),
            }
        )
        if host_dir is None and run.work_dir:
            host_dir = Path(run.work_dir)

    if not manifest or host_dir is None:
        return
    try:
        proc = await asyncio.create_subprocess_exec(
            "node",
            str(script),
            json.dumps(manifest, ensure_ascii=False),
            str(host_dir),
            cwd=str(runner_root),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=300)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        log.warning("批次聚合报告生成超时：%s", batch_id)
        return
    except OSError as exc:
        log.warning("批次聚合报告生成失败（无法启动 node）：%s", exc)
        return

    if proc.returncode != 0:
        log.warning(
            "批次聚合报告生成失败（exit=%s）：%s",
            proc.returncode,
            (stderr or b"").decode(errors="replace")[-500:],
        )
        return
    log.info(
        "批次 %s 聚合报告已生成：%s",
        batch_id,
        (stdout or b"").decode(errors="replace").strip()[-300:],
    )
