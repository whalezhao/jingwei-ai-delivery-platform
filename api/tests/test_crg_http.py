"""常驻 CRG HTTP server 池：复用 / 重启一次 / 失败回退 / LRU 回收。不起真实进程。"""

from __future__ import annotations

from vega.crg_http import CrgHttpPool


class FakeProc:
    def __init__(self) -> None:
        self.returncode = None
        self.terminated = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    def wait(self, timeout=None):
        return self.returncode


class FakeSpawner:
    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []
        self.procs: list[FakeProc] = []

    def __call__(self, repo: str, port: int, env):
        self.calls.append((repo, port))
        proc = FakeProc()
        self.procs.append(proc)
        return proc


def test_reuses_healthy_server():
    spawned = FakeSpawner()
    pool = CrgHttpPool(probe=lambda url, timeout: True, spawn=spawned)

    first = pool.url_for("/repo/a")
    second = pool.url_for("/repo/a")

    assert first is not None and first.startswith("http://127.0.0.1:")
    assert len(spawned.calls) == 1
    pool.close()
    assert spawned.procs[0].terminated


def test_unhealthy_server_restarts_once_then_falls_back():
    """健康检查失败 → 重启一次；新 server 仍不健康 → None，调用方回退 stdio。"""
    spawned = FakeSpawner()
    health = {"ok": True}

    pool = CrgHttpPool(
        probe=lambda url, timeout: health["ok"], spawn=spawned, ready_timeout=0.3
    )
    assert pool.url_for("/repo/a") is not None

    # 老进程健康检查失败，重启的那个也一直起不来
    health["ok"] = False
    assert pool.url_for("/repo/a") is None
    assert len(spawned.calls) == 2
    assert spawned.procs[0].terminated
    assert spawned.procs[1].terminated  # 未就绪的进程要收掉，不能留孤儿
    assert pool.url_for("/repo/a") is None  # 池里没有缓存，再来一轮仍是 None


def test_server_exits_early_returns_none():
    class DeadSpawner(FakeSpawner):
        def __call__(self, repo, port, env):
            proc = super().__call__(repo, port, env)
            proc.returncode = 1
            return proc

    pool = CrgHttpPool(probe=lambda url, timeout: False, spawn=DeadSpawner(), ready_timeout=5)
    assert pool.url_for("/repo/a") is None


def test_evicts_least_recently_used():
    spawned = FakeSpawner()
    pool = CrgHttpPool(max_servers=1, probe=lambda url, timeout: True, spawn=spawned)

    pool.url_for("/repo/a")
    pool.url_for("/repo/b")

    assert spawned.procs[0].terminated  # 只有 1 个名额，a 被回收
    assert set(pool._servers) == {"/repo/b"}
    pool.close()


def test_is_crg_http_argv_matches_uv_shim_layout():
    """uv 工具 shim 的 argv[0] 是 python，脚本名在 argv[1]；两种布局都要认。"""
    from vega.crg_http import _is_crg_http_argv

    shim = [
        "/root/.local/share/uv/tools/code-review-graph/bin/python",
        "/root/.local/bin/code-review-graph",
        "serve",
        "--http",
        "--repo",
        "/root/vega-workspace/x",
        "--port",
        "4123",
    ]
    assert _is_crg_http_argv(shim) is True
    assert _is_crg_http_argv(["code-review-graph", "serve", "--http"]) is True
    # stdio 模式（没有 --http）不动
    assert _is_crg_http_argv(["code-review-graph", "serve", "--repo", "/x"]) is False
    # claude 的 mcp-config 里带名字但不是 server 进程
    claude = ["/usr/local/bin/node", "claude", "-p", '--mcp-config={"mcpServers":{"code-review-graph":{"type":"http"}}}']
    assert _is_crg_http_argv(claude) is False
    assert _is_crg_http_argv([]) is False
