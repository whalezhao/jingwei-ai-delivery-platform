"""登录会话的「确保可用」逻辑：缓存判定、刷新、检查用例、文件锁。

worker 与调试台共用这一份：worker 直接调用（登录用例在本机执行），
调试台由 API 调用，登录用例在调试容器里执行 —— 只有 runner 的实现不同。

Vega 适配：project_id 是整数主键（vega project），其余逻辑与 aster 一致。
"""

import os
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select

from .models import (
    ProjectEnvironment,
    ProjectSessionConfig,
    ProjectSessionState,
    TestCase,
    TestCaseVersion,
)
from .runner import session as session_mod

# 编排节点一个用例一个 run；同一批次里已经检查过会话时，短时间内不再重复跑检查用例
SESSION_CHECK_GRACE_SECONDS = max(
    0, int(os.environ.get("SESSION_CHECK_GRACE_SECONDS", "120"))
)

# 跑一条会话用例（登录或检查）。关键字参数固定为 case / session_state / save_path：
#   session_state: 用哪份 storageState 启动浏览器（检查用例用）
#   save_path:     把本次登录产生的 storageState 写到哪里（登录用例用，可为 None）
SessionRunner = Callable[..., Awaitable[tuple[bool, str | None]]]


async def _latest_case_version(db, case_id: uuid.UUID) -> TestCaseVersion | None:
    return (
        await db.execute(
            select(TestCaseVersion)
            .where(TestCaseVersion.case_id == case_id)
            .order_by(TestCaseVersion.version_no.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def ensure_session(
    *,
    db,
    project_id: int | None,
    env_row: ProjectEnvironment,
    base_url: str | None,
    runner: SessionRunner,
    runner_root: Path,
    force_refresh: bool = False,
) -> tuple[Path | None, bool, str | None]:
    """确保当前环境有可用会话。返回 (缓存路径, 是否刷新, 错误)。"""
    if project_id is None:
        return None, False, None
    config = await db.get(ProjectSessionConfig, env_row.id)
    if config is None or not config.enabled or config.login_case_id is None:
        return None, False, None
    login_case = await db.get(TestCase, config.login_case_id)
    if login_case is None:
        return None, False, "登录会话用例不存在，请重新配置"
    check_case = (
        await db.get(TestCase, config.check_case_id) if config.check_case_id else None
    )
    latest = await _latest_case_version(db, login_case.id)
    version_id = latest.id if latest else None
    url_hash = session_mod.base_url_hash(base_url)
    cache_path = session_mod.storage_state_path(
        runner_root, config.project_id, env_row.id
    )
    storage_path = session_mod.storage_relative_path(config.project_id, env_row.id)

    async def current_state() -> ProjectSessionState | None:
        return (
            await db.execute(
                select(ProjectSessionState).where(
                    ProjectSessionState.project_id == config.project_id,
                    ProjectSessionState.environment_id == env_row.id,
                )
            )
        ).scalar_one_or_none()

    def valid(state: ProjectSessionState | None) -> bool:
        if state is None or not cache_path.is_file():
            return False
        if not session_mod.is_readable_storage_state(cache_path):
            return False
        if state.login_case_id != login_case.id:
            return False
        if state.login_case_version_id != version_id:
            return False
        if state.base_url_hash != url_hash:
            return False
        age = datetime.now(UTC) - state.refreshed_at
        return age.total_seconds() <= config.ttl_seconds

    async def refresh(*, allow_partial: bool) -> tuple[bool, str | None]:
        state = await current_state()
        if state is None:
            state = ProjectSessionState(
                project_id=config.project_id,
                environment_id=env_row.id,
                login_case_id=login_case.id,
                login_case_version_id=version_id,
                storage_path=storage_path,
                base_url_hash=url_hash,
            )
            db.add(state)
        temp = cache_path.with_name(f".storage.{uuid.uuid4().hex}.tmp")
        temp.parent.mkdir(parents=True, exist_ok=True)
        ok, error = await runner(
            case=login_case,
            session_state=None,
            save_path=temp,
        )
        # 登录动作可能已经成功，只是落地页不符合登录用例的最后一条断言（例如门户首页
        # 404）。有检查用例时先保留这份 storageState，交给检查用例判断能否使用。
        if not ok and not session_mod.keep_partial_login_state(
            allow_partial=allow_partial,
            state_readable=session_mod.is_readable_storage_state(temp),
        ):
            temp.unlink(missing_ok=True)
            state.last_error = error
            await db.flush()
            return False, error
        session_mod.install_storage_state(temp, cache_path)
        state.login_case_id = login_case.id
        state.login_case_version_id = version_id
        state.storage_path = storage_path
        state.base_url_hash = url_hash
        state.refreshed_at = datetime.now(UTC)
        state.last_used_at = datetime.now(UTC)
        state.last_checked_at = datetime.now(UTC)
        state.last_error = error
        await db.flush()
        return True, None

    def check_is_fresh(current: ProjectSessionState | None) -> bool:
        if current is None or current.last_checked_at is None:
            return False
        age = datetime.now(UTC) - current.last_checked_at
        return age.total_seconds() <= SESSION_CHECK_GRACE_SECONDS

    async def run_check() -> tuple[bool, str | None]:
        assert check_case is not None
        return await runner(
            case=check_case,
            session_state=cache_path,
            save_path=None,
        )

    state = await current_state()
    if not force_refresh and valid(state):
        if check_case is None:
            if state is not None:
                state.last_used_at = datetime.now(UTC)
                state.last_error = None
                await db.flush()
            return cache_path, False, None
        if check_is_fresh(state):
            if state is not None:
                state.last_used_at = datetime.now(UTC)
                state.last_error = None
                await db.flush()
            return cache_path, False, None
        check_ok, _check_error = await run_check()
        if check_ok:
            if state is not None:
                state.last_used_at = datetime.now(UTC)
                state.last_checked_at = datetime.now(UTC)
                state.last_error = None
                await db.flush()
            return cache_path, False, None
        # 缓存看起来有效，但登录后页面打不开：进入刷新流程

    try:
        async with session_mod.session_lock(runner_root, config.project_id, env_row.id):
            state = await current_state()
            if not force_refresh and valid(state) and check_case is None:
                if state is not None:
                    state.last_used_at = datetime.now(UTC)
                    state.last_error = None
                    await db.flush()
                return cache_path, False, None
            ok, error = await refresh(
                allow_partial=check_case is not None and not force_refresh
            )
            if not ok:
                return None, False, error or "登录会话初始化失败"

            if check_case is not None and not force_refresh:
                check_ok, check_error = await run_check()
                if not check_ok:
                    ok, error = await refresh(allow_partial=False)
                    if not ok:
                        return None, False, error or "登录会话刷新失败"
                    check_ok, check_error = await run_check()
                    if not check_ok:
                        return None, False, check_error or "登录会话检查失败"
            state = await current_state()
            if state is not None:
                state.last_used_at = datetime.now(UTC)
                state.last_checked_at = datetime.now(UTC)
                state.last_error = None
                await db.flush()
            return cache_path, True, None
    except OSError as exc:
        return None, False, f"登录会话缓存不可用：{exc}"