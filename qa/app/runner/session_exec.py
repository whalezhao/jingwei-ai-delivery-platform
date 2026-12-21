"""跑一次登录/检查用例（不产生用户可见的 Run）。

worker 与调试台（playground 容器里的登录进程）共用这一份执行逻辑：
worker 直接调用，调试台通过 app.runner.session_cli 调用。
"""

import shutil
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from . import execute as exec_mod
from . import parsers, staging
from . import session as session_mod
from .env import build_env

if TYPE_CHECKING:
    from ..models import TestCase


async def run_session_case(
    *,
    case: "TestCase",
    runner_root: Path,
    runner_env: dict[str, str],
    system_overrides: dict[str, str],
    secret_vars: dict[str, str],
    variables: dict[str, str],
    base_url: str | None,
    system_id: int | None,
    case_timeout_ms: int,
    cache: bool,
    session_state: Path | None,
    save_path: Path | None,
    proxy_url: str | None = None,
    execute_timeout_ms: int | None = None,
) -> tuple[bool, str | None]:
    """跑一次登录/检查用例，不创建用户可见的 Run。"""
    run_id = uuid.uuid4()
    try:
        staged = staging.stage(
            runner_root=runner_root,
            run_id=run_id,
            cases=[(case.id, case.yaml_content)],
            base_url=base_url,
            retry=0,
            timeout_ms=case_timeout_ms,
            variables=variables,
            files=[],
        )
    except (OSError, ValueError) as exc:
        return False, f"准备会话用例失败：{exc}"

    try:
        outcome = await exec_mod.execute(
            runner_root=runner_root,
            staged=staged,
            env=build_env(
                runner_env,
                staged,
                runner_root,
                system_overrides,
                secret_vars,
                system_id=system_id,
                cache=cache,
                session_state=session_state,
                session_save_path=save_path,
                proxy_url=proxy_url,
                base_url=base_url,
            ),
            timeout_ms=execute_timeout_ms
            or max(case_timeout_ms * 2, 120_000),
        )
        summary = parsers.parse_summary(staged.result_dir)
        status, error = parsers.run_outcome(
            summary, cancelled=outcome.cancelled, timed_out=outcome.timed_out
        )
        if outcome.spawn_error:
            return False, outcome.spawn_error
        if status != "succeeded" or (summary.failed or 0) > 0:
            errors_text = "；".join(summary.errors) if summary.errors else ""
            detail = error or errors_text or "用例未通过"
            tail = (outcome.stdout_tail or "").strip()[-800:]
            return False, f"{detail}" + (f"\n{tail}" if tail else "")
        if (summary.total or 0) < 1:
            return False, "会话用例没有产出结果"
        if save_path is not None and not session_mod.is_readable_storage_state(save_path):
            return False, "登录用例执行了，但没有生成可用的 storageState"
        return True, None
    finally:
        shutil.rmtree(staged.work_dir, ignore_errors=True)
