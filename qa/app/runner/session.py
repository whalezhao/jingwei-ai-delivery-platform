"""登录会话缓存的路径、原子写入和跨进程锁。

与 aster 版本的差别只有项目 id 的类型：Vega 的 project 是整数主键，
环境仍是 UUID。路径按 `<project>/<environment>/storage.json` 分层。
"""

import asyncio
import fcntl
import hashlib
import json
import os
import shutil
import uuid
from contextlib import asynccontextmanager
from pathlib import Path


def session_root(runner_root: Path) -> Path:
    return runner_root / "midscene_run" / "sessions"


def session_dir(runner_root: Path, project_id: int, environment_id: uuid.UUID) -> Path:
    return session_root(runner_root) / str(project_id) / str(environment_id)


def storage_relative_path(project_id: int, environment_id: uuid.UUID) -> str:
    return f"{project_id}/{environment_id}/storage.json"


def storage_state_path(
    runner_root: Path, project_id: int, environment_id: uuid.UUID
) -> Path:
    return session_dir(runner_root, project_id, environment_id) / "storage.json"


def base_url_hash(base_url: str | None) -> str:
    return hashlib.sha256((base_url or "").encode("utf-8")).hexdigest()[:32]


def is_readable_storage_state(path: Path) -> bool:
    """storageState 至少要是一个 JSON 对象；损坏缓存按未命中处理。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return isinstance(data, dict) and (
        isinstance(data.get("cookies"), list) or isinstance(data.get("origins"), list)
    )


def keep_partial_login_state(*, allow_partial: bool, state_readable: bool) -> bool:
    """登录用例未通过时，若这次执行仍生成了 storageState，交给检查用例裁决。"""
    return allow_partial and state_readable


def install_storage_state(temp: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    os.replace(temp, target)
    try:
        target.chmod(0o600)
    except OSError:
        pass


def remove_session(
    runner_root: Path, project_id: int, environment_id: uuid.UUID
) -> None:
    target = session_dir(runner_root, project_id, environment_id).resolve()
    root = session_root(runner_root).resolve()
    if target.is_relative_to(root) and target != root and target.is_dir():
        shutil.rmtree(target, ignore_errors=True)


def remove_project_sessions(runner_root: Path, project_id: int) -> None:
    target = (session_root(runner_root) / str(project_id)).resolve()
    root = session_root(runner_root).resolve()
    if target.is_relative_to(root) and target != root and target.is_dir():
        shutil.rmtree(target, ignore_errors=True)


@asynccontextmanager
async def session_lock(runner_root: Path, project_id: int, environment_id: uuid.UUID):
    """同一项目/环境只允许一个 worker 刷新会话。

    登录用例要跑几十秒到几分钟，所以必须异步等锁：阻塞 flock 会冻住整个 worker
    事件循环（心跳、子进程回收全停），两个槽位抢同一环境时直接自锁死。
    """
    directory = session_dir(runner_root, project_id, environment_id)
    directory.mkdir(parents=True, exist_ok=True)
    lock_path = directory / ".lock"
    with lock_path.open("w") as handle:
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                await asyncio.sleep(0.5)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)