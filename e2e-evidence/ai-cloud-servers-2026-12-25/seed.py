"""为 item 330「AI 云服务器」页面 e2e 准备临时 SQLite 库（不碰真实数据）。

用法（在 api/ 下，env 见 README）：
    uv run python ../e2e-evidence/ai-cloud-servers-2026-12-25/seed.py
"""

import asyncio
from datetime import timedelta

from vega.auth import bootstrap_admin
from vega.db import init_db, sessionmaker
from vega.models import RunnerNode, RunnerTask, utcnow


async def main() -> None:
    await init_db()
    async with sessionmaker()() as db:
        await bootstrap_admin(db)
        now = utcnow()
        nodes = {
            "ai-cloud-1": RunnerNode(name="ai-cloud-1", token_hash="e2e-1", status="online", last_heartbeat=now),
            "ai-cloud-2": RunnerNode(name="ai-cloud-2", token_hash="e2e-2", status="online", last_heartbeat=now),
            "ai-cloud-3": RunnerNode(name="ai-cloud-3", token_hash="e2e-3", status="online", last_heartbeat=now),
            # 状态仍写 online，但心跳停在 10 分钟前：验证后端 90s 超时兜底判离线
            "ai-cloud-4": RunnerNode(
                name="ai-cloud-4",
                token_hash="e2e-4",
                status="online",
                last_heartbeat=now - timedelta(seconds=600),
            ),
        }
        db.add_all(nodes.values())
        await db.flush()

        def task(node: RunnerNode, task_type: str, status: str = "running") -> RunnerTask:
            return RunnerTask(type=task_type, payload={}, status=status, runner_id=node.id)

        n1, n2, n4 = nodes["ai-cloud-1"], nodes["ai-cloud-2"], nodes["ai-cloud-4"]
        db.add_all(
            [
                # ai-cloud-1: 方案 1 / 开发 2 / 评审 2（mr_review + egm_review）/ 其他 1（egm_job）
                task(n1, "plan_turn"),
                task(n1, "dev_task"),
                task(n1, "dev_task", "claimed"),
                task(n1, "mr_review"),
                task(n1, "egm_review", "claimed"),
                task(n1, "egm_job"),
                # 非运行态不计入
                task(n1, "dev_task", "done"),
                task(n1, "dev_task", "queued"),
                # ai-cloud-2: 开发 1
                task(n2, "dev_task"),
                # ai-cloud-3: 空闲（无任务）
                # ai-cloud-4: 离线但仍有 2 个运行中任务（不计入概览进程数）
                task(n4, "dev_task"),
                task(n4, "dev_task", "claimed"),
            ]
        )
        await db.commit()
    print("seeded 4 cloud servers / 9 active tasks")


if __name__ == "__main__":
    asyncio.run(main())
