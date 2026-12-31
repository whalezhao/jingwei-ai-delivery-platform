from __future__ import annotations

from collections.abc import AsyncIterator
from functools import lru_cache

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from .config import get_settings


class Base(DeclarativeBase):
    pass


@lru_cache
def _engine() -> AsyncEngine:
    # sqlite 需要关 check_same_thread + busy timeout（并发写锁等待）；PG 不受影响
    url = get_settings().database_url
    args = {"check_same_thread": False, "timeout": 30} if url.startswith("sqlite") else {}
    return create_async_engine(url, connect_args=args)


@lru_cache
def _sessionmaker() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(_engine(), expire_on_commit=False)


async def get_db() -> AsyncIterator[AsyncSession]:
    async with _sessionmaker()() as session:
        yield session


def sessionmaker() -> async_sessionmaker[AsyncSession]:
    return _sessionmaker()


def engine() -> AsyncEngine:
    return _engine()


async def init_db() -> None:
    # dev 阶段 create_all；部署前引入 Alembic（见 DESIGN.md 风险表）
    from . import models  # noqa: F401 确保模型注册

    async with _engine().begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_migrate_multi_repo)
        await conn.run_sync(_migrate_runner_boot)
        await conn.run_sync(_migrate_dispatch_error)
        await conn.run_sync(_migrate_llm_auto_compact)
        await conn.run_sync(_migrate_bug_feedback)
        await conn.run_sync(_migrate_system_dev_base_branch)
        await conn.run_sync(_migrate_dev_task_retry)
        await conn.run_sync(_migrate_auto_deploy)
        await conn.run_sync(_migrate_fine_tune)


def _migrate_multi_repo(conn) -> None:
    """多仓改造的幂等启动迁移：create_all 只建缺失表、不给已有表加列。

    SQLite 与 PG 都要能跑、重复启动不报错：列是否存在用 inspector 判断
    （SQLite 没有 ADD COLUMN IF NOT EXISTS），回填全部用 WHERE 收口。
    """
    from sqlalchemy import inspect, text

    columns = {c["name"] for c in inspect(conn).get_columns("dev_task")}
    if "system_id" not in columns:
        conn.execute(text("ALTER TABLE dev_task ADD COLUMN system_id INTEGER"))
    # 存量任务归属其需求的主仓；之后再新建的任务会显式写 system_id
    conn.execute(
        text(
            "UPDATE dev_task SET system_id = ("
            "SELECT r.system_id FROM requirement r WHERE r.id = dev_task.requirement_id"
            ") WHERE system_id IS NULL"
        )
    )
    # 每个需求至少一条 primary 关联，存量单仓需求立刻能被关联仓筛选/部署反查命中。
    # JOIN dev_system：requirement_system.system_id 有外键，历史脏数据（系统已删）不能拖垮启动。
    conn.execute(
        text(
            "INSERT INTO requirement_system (requirement_id, system_id, role) "
            "SELECT r.id, r.system_id, 'primary' FROM requirement r "
            "JOIN dev_system s ON s.id = r.system_id "
            "WHERE NOT EXISTS ("
            "SELECT 1 FROM requirement_system rs "
            "WHERE rs.requirement_id = r.id AND rs.system_id = r.system_id"
            ")"
        )
    )


def _migrate_runner_boot(conn) -> None:
    """runner 进程标识列：同名 runner 重启复用 node 行，靠它扫出上一进程遗留的 running。"""
    from sqlalchemy import inspect, text

    columns = {c["name"] for c in inspect(conn).get_columns("runner_task")}
    if "runner_boot_id" not in columns:
        conn.execute(text("ALTER TABLE runner_task ADD COLUMN runner_boot_id VARCHAR(64)"))


def _migrate_dispatch_error(conn) -> None:
    """开发任务失败原因列（deploy/migrations/2026-12-02-dispatch-error.sql）：老库缺列会让
    /api/workbench、/api/dev-tasks 等所有读 dev_task 的接口 500。幂等补列，SQLite/PG 通用。"""
    from sqlalchemy import inspect, text

    columns = {c["name"] for c in inspect(conn).get_columns("dev_task")}
    if "dispatch_error" not in columns:
        conn.execute(text("ALTER TABLE dev_task ADD COLUMN dispatch_error TEXT"))


def _migrate_llm_auto_compact(conn) -> None:
    """人员/研发组自动压缩阈值列（deploy/migrations/2026-12-17-llm-auto-compact.sql）：
    create_all 不给已有表加列，幂等补列，SQLite/PG 通用。"""
    from sqlalchemy import inspect, text

    insp = inspect(conn)
    for table in ("person", "dev_group"):
        columns = {c["name"] for c in insp.get_columns(table)}
        if "llm_auto_compact" not in columns:
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN llm_auto_compact VARCHAR(16)"))


def _migrate_bug_feedback(conn) -> None:
    """Bug 反馈链字段（deploy/migrations/2026-12-21-bug-feedback.sql）：幂等补列，SQLite/PG 通用。"""
    from sqlalchemy import inspect, text

    columns = {c["name"] for c in inspect(conn).get_columns("requirement")}
    if "parent_requirement_id" not in columns:
        conn.execute(text("ALTER TABLE requirement ADD COLUMN parent_requirement_id INTEGER"))
    if "bug_round" not in columns:
        conn.execute(text("ALTER TABLE requirement ADD COLUMN bug_round INTEGER NOT NULL DEFAULT 0"))
    if "iteration_branches" not in columns:
        conn.execute(text("ALTER TABLE requirement ADD COLUMN iteration_branches JSON"))


def _migrate_system_dev_base_branch(conn) -> None:
    """系统 AI 开发基准分支列（deploy/migrations/2026-12-21-system-dev-base-branch.sql）：
    幂等补列，SQLite/PG 通用。"""
    from sqlalchemy import inspect, text

    columns = {c["name"] for c in inspect(conn).get_columns("dev_system")}
    if "dev_base_branch" not in columns:
        conn.execute(text("ALTER TABLE dev_system ADD COLUMN dev_base_branch VARCHAR(64)"))


def _migrate_dev_task_retry(conn) -> None:
    """失败任务自动重试次数列（deploy/migrations/2026-12-22-dev-task-retry.sql）：
    幂等补列，SQLite/PG 通用。"""
    from sqlalchemy import inspect, text

    columns = {c["name"] for c in inspect(conn).get_columns("dev_task")}
    if "retry_count" not in columns:
        conn.execute(text("ALTER TABLE dev_task ADD COLUMN retry_count INTEGER NOT NULL DEFAULT 0"))


def _migrate_auto_deploy(conn) -> None:
    """系统自动部署开关 + 虚拟部署标记（deploy/migrations/2026-12-23-system-auto-deploy.sql）：
    幂等补列，SQLite/PG 通用。"""
    from sqlalchemy import inspect, text

    columns = {c["name"] for c in inspect(conn).get_columns("dev_system")}
    if "auto_deploy" not in columns:
        conn.execute(
            text("ALTER TABLE dev_system ADD COLUMN auto_deploy BOOLEAN NOT NULL DEFAULT TRUE")
        )
    columns = {c["name"] for c in inspect(conn).get_columns("deploy_event")}
    if "is_virtual" not in columns:
        conn.execute(
            text("ALTER TABLE deploy_event ADD COLUMN is_virtual BOOLEAN NOT NULL DEFAULT FALSE")
        )


def _migrate_fine_tune(conn) -> None:
    """微调功能：dev_system.preview_config 列（deploy/migrations/2026-12-31-fine-tune.sql）：
    幂等补列，SQLite/PG 通用。fine_tune_* 新表由 create_all 建，旧库启动时也会补齐。"""
    from sqlalchemy import inspect, text

    columns = {c["name"] for c in inspect(conn).get_columns("dev_system")}
    if "preview_config" not in columns:
        conn.execute(text("ALTER TABLE dev_system ADD COLUMN preview_config JSON"))


async def backup_sqlite_db(keep: int = 7) -> str | None:
    """SQLite 一致性备份到同目录 backups/，保留最近 keep 份；PG 返回 None。

    用 sqlite3 backup API 而不是 cp：备份瞬间可能正有写入，cp 会拿到撕裂页。
    """
    import asyncio
    import datetime
    import sqlite3
    from pathlib import Path

    url = get_settings().database_url
    if not url.startswith("sqlite+aiosqlite://"):
        return None
    raw = url.removeprefix("sqlite+aiosqlite://")
    if raw.startswith("//"):  # ////绝对路径 会剩个双斜杠
        raw = raw[1:]
    src_path = Path(raw)
    if not src_path.exists():
        return None

    def _copy() -> str:
        dst_dir = src_path.parent / "backups"
        dst_dir.mkdir(exist_ok=True)
        dst = dst_dir / f"{src_path.stem}-{datetime.datetime.utcnow():%Y%m%d-%H%M%S-%f}{src_path.suffix}"
        with sqlite3.connect(str(src_path)) as s, sqlite3.connect(str(dst)) as d:
            s.backup(d)
        olds = sorted(dst_dir.glob(f"{src_path.stem}-*{src_path.suffix}"))
        for stale in olds[:-keep]:
            stale.unlink()
        return str(dst)

    return await asyncio.to_thread(_copy)
