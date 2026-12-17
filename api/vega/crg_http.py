"""CRG 常驻 HTTP MCP：复用已加载的 server，省掉每轮 stdio 子进程 ~5s 的 Python 冷启动。

按仓库缓存进程，最多 max_servers 个，超出按最近最少使用回收；每轮起 CLI 前做一次
1.5s 内的健康检查，不健康就重启一次，仍失败返回 None——调用方回退原来的 stdio 配置，
不因为 MCP 起不来让对话失败。
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import signal
import socket
import subprocess
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

# 冷启：import fastmcp 约 4.5s，20MB graph.db 加载 + 容器负载下实测可超过 15s；后台起，不占本轮 prep
READY_TIMEOUT = 45.0
# 每轮起 CLI 前的健康检查上限（预热后 initialize 约 70ms）
PROBE_TIMEOUT = 1.5
# 后台起失败后的退避：连续追问间隔很短，别每轮都去撞一次冷启
START_BACKOFF = 30.0


@dataclass
class _Server:
    repo: str
    port: int
    url: str
    proc: subprocess.Popen
    last_used: float


def _probe(url: str, timeout: float) -> bool:
    """MCP initialize 探活：进程在听端口不代表工具已就绪。"""
    body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "vega-runner", "version": "1"},
            },
        }
    ).encode()
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status == 200
    except (OSError, ValueError):
        return False


def _spawn(repo: str, port: int, env: dict[str, str] | None) -> subprocess.Popen:
    # cwd 与 --repo 都钉到同一个仓：模型省略 repo_root 时 server 的默认回退就是本轮 cwd
    return subprocess.Popen(
        [
            "code-review-graph",
            "serve",
            "--http",
            "--repo",
            repo,
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=repo,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _is_crg_http_argv(argv: list[str]) -> bool:
    """是不是本模块起的那个 server 进程。

    uv 装的工具 shim 会把 argv 变成
    `python /root/.local/bin/code-review-graph serve --http ...`，
    所以脚本名在前两位都可能出现；claude 的 --mcp-config 里也带这个名字，但它
    argv 里没有 `serve` + `--http` 这一对，不会误中。
    """
    script = any(a.rstrip("/").endswith("code-review-graph") for a in argv[:2])
    return script and "serve" in argv and "--http" in argv


def _reap_stale() -> None:
    """收掉上一个 runner 进程留下的 server（runner 被 SIGKILL 时才会残留）。

    只在容器内（有 /proc）生效；容器整体重建时进程随命名空间消失，无需处理。
    """
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return
    me = os.getpid()
    for entry in proc_root.iterdir():
        if not entry.name.isdigit() or int(entry.name) == me:
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        argv = [a.decode(errors="replace") for a in raw.split(b"\0") if a]
        if _is_crg_http_argv(argv):
            try:
                os.kill(int(entry.name), signal.SIGTERM)
                log.warning("收掉遗留的 CRG HTTP server：pid=%s", entry.name)
            except OSError:
                pass


class CrgHttpPool:
    def __init__(
        self,
        env: dict[str, str] | None = None,
        max_servers: int = 4,
        probe=_probe,
        spawn=_spawn,
        ready_timeout: float = READY_TIMEOUT,
        start_backoff: float = START_BACKOFF,
    ) -> None:
        self.env = env
        self.max_servers = max_servers
        self._probe = probe
        self._spawn = spawn
        self._ready_timeout = ready_timeout
        self._start_backoff = start_backoff
        self._servers: dict[str, _Server] = {}
        # 后台冷启的同一仓库单飞 + 失败退避（都是 monotonic 时刻）
        self._starting: set[str] = set()
        self._retry_at: dict[str, float] = {}
        self._lock = threading.Lock()
        _reap_stale()
        atexit.register(self.close)

    def url_for(self, repo: str) -> str | None:
        """该仓库常驻 server 的 MCP URL；任何一步失败返回 None（调用方回退 stdio）。

        阻塞版：冷启当场等就绪。对话轮用 url_if_ready（不等冷启），它只给测试/预建用。
        """
        srv = self._servers.get(repo)
        if srv is not None:
            if srv.proc.poll() is None and self._probe(srv.url, PROBE_TIMEOUT):
                with self._lock:
                    srv.last_used = time.monotonic()
                return srv.url
            # 不健康：回收掉（下面 _start），仍失败就交给调用方回退
            self._kill(repo, srv)
        return self._start(repo)

    def url_if_ready(self, repo: str) -> tuple[str | None, str]:
        """本轮立刻能用的 URL；冷启只丢后台，绝不在本轮等。

        返回 (url, state)，state 写进 plan_timing 的 crg_warm：
        ready=本轮命中常驻 server；starting=后台正在起，本轮回退 stdio；
        backoff=刚起失败，退避中，本轮回退 stdio。
        """
        srv = self._servers.get(repo)
        if srv is not None and srv.proc.poll() is None and self._probe(srv.url, PROBE_TIMEOUT):
            with self._lock:
                srv.last_used = time.monotonic()
            return srv.url, "ready"
        if srv is not None:
            self._kill(repo, srv, block=False)
        with self._lock:
            if repo in self._starting:
                return None, "starting"
            if time.monotonic() < self._retry_at.get(repo, 0.0):
                return None, "backoff"
            self._starting.add(repo)
        threading.Thread(target=self._warm, args=(repo,), daemon=True).start()
        return None, "starting"

    def _warm(self, repo: str) -> None:
        """后台把 server 起到就绪；失败记退避，别让每轮都去撞一次 15s 冷启。"""
        ok = False
        try:
            ok = self._start(repo) is not None
        except Exception:  # noqa: BLE001 后台线程的异常没人接，只能自己兜住
            log.warning("CRG HTTP server 后台启动异常：%s", repo, exc_info=True)
        finally:
            with self._lock:
                self._starting.discard(repo)
                if ok:
                    self._retry_at.pop(repo, None)
                else:
                    self._retry_at[repo] = time.monotonic() + self._start_backoff

    def _start(self, repo: str) -> str | None:
        self._evict()
        try:
            port = _free_port()
            proc = self._spawn(repo, port, self.env)
        except OSError:
            log.warning("CRG HTTP server 启动失败：%s", repo, exc_info=True)
            return None
        url = f"http://127.0.0.1:{port}/mcp"
        deadline = time.monotonic() + self._ready_timeout
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                log.warning("CRG HTTP server 提前退出：%s rc=%s", repo, proc.returncode)
                return None
            if self._probe(url, 1.0):
                prev = self._servers.get(repo)
                with self._lock:
                    self._servers[repo] = _Server(repo, port, url, proc, time.monotonic())
                if prev is not None:
                    _terminate(prev.proc)
                return url
            time.sleep(0.1)
        _terminate(proc)
        log.warning("CRG HTTP server %.0fs 内未就绪：%s", self._ready_timeout, repo)
        return None

    def _evict(self) -> None:
        while True:
            with self._lock:
                if len(self._servers) < self.max_servers:
                    return
                oldest = min(self._servers.values(), key=lambda s: s.last_used)
            self._kill(oldest.repo, oldest)

    def _kill(self, repo: str, expect: _Server | None = None, *, block: bool = True) -> None:
        """回收仓库的 server；expect 给了就只回收同一个实例（别误杀刚起好的那份）。

        block=False 用于对话轮：卡死的 server 收尾最多等 5s，不能算进本轮 prep。
        """
        with self._lock:
            srv = self._servers.get(repo)
            if srv is None or (expect is not None and srv is not expect):
                return
            self._servers.pop(repo, None)
        if block:
            _terminate(srv.proc)
        else:
            threading.Thread(target=_terminate, args=(srv.proc,), daemon=True).start()

    def close(self) -> None:
        with self._lock:
            servers = list(self._servers.values())
        for srv in servers:
            self._kill(srv.repo, srv)


def _terminate(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
