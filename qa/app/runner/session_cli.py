"""在调试容器里跑一次登录/检查用例。

playground-server.mjs 通过 `python -m app.runner.session_cli` 启动：
stdin 收 JSON，stdout 回一行 JSON。刻意不碰数据库 —— 调试容器没有 DATABASE_URL，
所有配置（用例 YAML、变量、模型、数据源）都由 API 随请求传进来。
"""

import asyncio
import json
import sys
import traceback
import uuid
from dataclasses import dataclass
from pathlib import Path

from ..config import get_settings
from . import session_exec, staging


@dataclass
class _Case:
    id: uuid.UUID
    yaml_content: str


def _case_id(value) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return uuid.uuid4()


def _int_id(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


async def _run(payload: dict) -> dict:
    yaml_content = payload.get("caseYaml")
    if not isinstance(yaml_content, str) or not yaml_content.strip():
        return {"ok": False, "error": "缺少登录用例内容", "storageState": None}

    settings = get_settings()
    runner_root = settings.runner_path
    project_text = payload.get("projectId")
    project_id = _int_id(project_text) if project_text else None
    want_storage = bool(payload.get("wantStorage"))
    save_path = Path(payload["savePath"]) if payload.get("savePath") else None
    storage_path = (
        Path(payload["storageStatePath"])
        if payload.get("storageStatePath")
        else None
    )
    timeout_ms = int(payload.get("timeoutMs") or settings.case_timeout_ms)
    # 让执行器比外层 HTTP 提前几秒收尾，避免被容器控制端直接 SIGKILL
    execute_timeout_ms = max(30_000, timeout_ms - 5_000)

    ok, error = await session_exec.run_session_case(
        case=_Case(id=_case_id(payload.get("caseId")), yaml_content=yaml_content),
        runner_root=runner_root,
        runner_env=staging.load_runner_env(runner_root),
        system_overrides=payload.get("modelEnv") or {},
        secret_vars=payload.get("secretEnv") or {},
        variables=payload.get("variables") or {},
        base_url=payload.get("baseUrl"),
        system_id=project_id,
        case_timeout_ms=min(settings.case_timeout_ms, execute_timeout_ms),
        cache=True,
        session_state=storage_path,
        save_path=save_path,
        proxy_url=payload.get("proxy"),
        execute_timeout_ms=execute_timeout_ms,
    )
    storage = None
    # 登录用例可能因断言失败提前结束（例如环境落地页 404），但 teardown 已写出
    # storageState；是否可用交给上层 ensure_session 的检查用例裁决，不能在这里丢弃。
    if want_storage and save_path is not None and save_path.is_file():
        try:
            storage = json.loads(save_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            return {
                "ok": False,
                "error": f"读取 storageState 失败：{exc}",
                "storageState": None,
            }
    return {"ok": ok, "error": error, "storageState": storage}


def main() -> None:
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        result = {"ok": False, "error": f"请求格式错误：{exc}", "storageState": None}
    else:
        try:
            result = asyncio.run(_run(payload))
        except Exception as exc:  # noqa: BLE001 - 任何异常都要回给 API，不能只留堆栈
            traceback.print_exc(file=sys.stderr)
            result = {"ok": False, "error": f"登录用例执行异常：{exc}", "storageState": None}
    sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    main()
