"""执行器子进程环境。

放在 app 层（不依赖数据库）是因为除 worker 外，调试容器里的登录会话进程也要用：
同样的模型配置、变量、缓存目录和 storageState 注入方式，不能有两套。
"""

import json
import logging
import os
import uuid
from pathlib import Path

from . import staging

log = logging.getLogger(__name__)


def build_env(
    runner_env: dict[str, str],
    staged: staging.StagedRun,
    runner_root: Path,
    system_overrides: dict[str, str] | None = None,
    secret_env: dict[str, str] | None = None,
    system_id: int | None = None,
    cache: bool = True,
    session_state: Path | None = None,
    session_save_path: Path | None = None,
    proxy_url: str | None = None,
    base_url: str | None = None,
) -> dict[str, str]:
    """组装子进程环境。

    顺序很重要，后面的赢：
        父进程环境（node 需要 PATH/HOME）
      → runner/.env（全局默认）
      → 系统级模型配置（本次执行所属系统的覆盖）
      → 环境密钥（YAML 里用 ${{KEY}} 引用）
      → 本次执行的固定值（RUN_DIR / HEADLESS / 登录态）
    """
    env = dict(os.environ)
    env.update(runner_env)
    # 执行器/浏览器不需要这些；别把数据库密码和平台签名密钥带进子进程
    for secret_key in (
        "DATABASE_URL",
        "SECRET_KEY",
        "ENVIRONMENT_SECRET_KEY",
        "POSTGRES_PASSWORD",
    ):
        env.pop(secret_key, None)
    env.update(system_overrides or {})
    env.update(secret_env or {})
    # 每个 run 一个独立的 MIDSCENE_RUN_DIR —— log 因此天然只含本次执行
    env["MIDSCENE_RUN_DIR"] = staging.midscene_run_dir(staged)
    # 缓存目录不能跟着 MIDSCENE_RUN_DIR 走，否则每次执行都是冷缓存。
    # 调试试跑可以按次关掉：读不到就既不读旧结果，也不会写坏共享缓存。
    if cache:
        env["QA_CACHE_DIR"] = str(staging.shared_cache_dir(runner_root, system_id))
    else:
        env.pop("QA_CACHE_DIR", None)
    env.setdefault("HEADLESS", "true")
    env["QA_FILES"] = json.dumps(staged.files, ensure_ascii=False)
    env["QA_FILES_DIR"] = str(staged.files_dir)
    if session_state is not None:
        env["QA_SESSION_STATE"] = str(session_state)
    else:
        env.pop("QA_SESSION_STATE", None)
    if session_save_path is not None:
        env["QA_SESSION_SAVE_PATH"] = str(session_save_path)
    else:
        env.pop("QA_SESSION_SAVE_PATH", None)
    if base_url:
        env["QA_BASE_URL"] = base_url
    else:
        env.pop("QA_BASE_URL", None)
    if proxy_url:
        env["QA_PROXY_SERVER"] = proxy_url
    else:
        env.pop("QA_PROXY_SERVER", None)

    # 复刻参考实现的做法：每次执行换一个上游会话头，避免所有 run 挤在同一个会话里
    raw = env.get("MIDSCENE_MODEL_INIT_CONFIG_JSON")
    if raw:
        try:
            config = json.loads(raw)
            headers = config.setdefault("defaultHeaders", {})
            headers["x-opencode-session"] = f"ses_{uuid.uuid4().hex[:13]}"
            env["MIDSCENE_MODEL_INIT_CONFIG_JSON"] = json.dumps(
                config, ensure_ascii=False
            )
        except (json.JSONDecodeError, AttributeError):
            # 用户手写的 init config 不是合法 JSON，保持原样别搞坏
            log.warning("MIDSCENE_MODEL_INIT_CONFIG_JSON 不是合法 JSON，按原样传递")
    return env
