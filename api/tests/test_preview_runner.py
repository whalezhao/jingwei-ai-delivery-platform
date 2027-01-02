"""preview_runner 单测：自动识别命令参数转发 + PreviewManager 依赖自动安装。"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
from pathlib import Path

import pytest

from vega import preview_runner as pr


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _write_server(path: Path) -> None:
    path.write_text(
        """import http.server, os
port = int(os.environ["PORT"])
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")
    def log_message(self, *a):
        pass
http.server.HTTPServer(("0.0.0.0", port), H).serve_forever()
""",
        encoding="utf-8",
    )


def _write_pkg(
    wt: Path,
    *,
    dep: str | None = "vite",
    script_name: str = "dev",
    script_body: str = "vite --mode dev",
) -> None:
    pkg: dict = {"scripts": {script_name: script_body, "test": "vitest run"}}
    if dep == "vite":
        pkg["devDependencies"] = {"vite": "^5"}
    elif dep == "next":
        pkg["dependencies"] = {"next": "^14"}
    (wt / "package.json").write_text(json.dumps(pkg), encoding="utf-8")


def _write_fake_pnpm(
    fakebin: Path,
    *,
    create_bin: bool = True,
    sleep_s: float = 0.0,
    fail_code: int | None = None,
    marker_name: str = "install.log",
) -> Path:
    fakebin.mkdir(parents=True, exist_ok=True)
    pm = fakebin / "pnpm"
    lines = [
        "#!/bin/sh",
        'LOG="$(dirname "$0")/' + marker_name + '"',
        'if [ "$1" = "install" ]; then',
        '  echo "install:$*" >> "$LOG"',
    ]
    if sleep_s:
        lines.append(f"  sleep {sleep_s}")
    if fail_code is not None:
        lines.append('  echo "fake install failed boom" >&2')
        lines.append(f"  exit {fail_code}")
    else:
        lines.append('  echo "fake pnpm install output"')
        if create_bin:
            lines.append("  mkdir -p node_modules/.bin")
            lines.append("  printf '#!/bin/sh\\nexit 0\\n' > node_modules/.bin/vite")
            lines.append("  chmod +x node_modules/.bin/vite")
        lines.append("  exit 0")
    lines += [
        "fi",
        'if [ "$1" = "run" ]; then',
        "  shift 2",
        '  [ "$1" = "--" ] && shift',
        "  while [ $# -gt 0 ]; do",
        '    case "$1" in',
        '      --port) export PORT="$2"; shift 2 ;;',
        '      --host) shift 2 ;;',
        "      *) shift ;;",
        "    esac",
        "  done",
        "  exec python3 server.py",
        "fi",
        "exit 1",
    ]
    pm.write_text("\n".join(lines) + "\n", encoding="utf-8")
    pm.chmod(0o755)
    return pm


# ---------------------------------------------------------------- _detect_frontend


@pytest.mark.parametrize(
    ("pm", "lockfile"),
    [("pnpm", "pnpm-lock.yaml"), ("npm", "package-lock.json"), ("yarn", "yarn.lock")],
)
def test_detect_frontend_command_passthrough_matrix(tmp_path, pm, lockfile):
    """pnpm/yarn 直接转发参数（无 --），npm 保留 --；vite/next/其它脚本。"""
    wt = tmp_path / f"{pm}-app"
    wt.mkdir()
    (wt / lockfile).write_text("", encoding="utf-8")

    _write_pkg(wt, dep="vite", script_body="vite --mode dev")
    spec = pr._detect_frontend(wt, 6201)
    expected_vite = (
        "npm run dev -- --host 0.0.0.0 --port 6201"
        if pm == "npm"
        else f"{pm} run dev --host 0.0.0.0 --port 6201"
    )
    assert spec["cmd"] == expected_vite
    assert spec["install_cmd"] == pr._install_command(pm)
    assert spec["required_bin"] == "vite"

    _write_pkg(wt, dep="next", script_body="next dev")
    spec = pr._detect_frontend(wt, 6202)
    expected_next = (
        "npm run dev -- -H 0.0.0.0 -p 6202"
        if pm == "npm"
        else f"{pm} run dev -H 0.0.0.0 -p 6202"
    )
    assert spec["cmd"] == expected_next
    assert spec["required_bin"] == "next"

    _write_pkg(wt, dep=None, script_body="node server.mjs")
    spec = pr._detect_frontend(wt, 6203)
    expected_other = f"{pm} run dev"
    assert spec["cmd"] == expected_other
    assert spec["required_bin"] is None


def test_detect_frontend_pnpm_workspace(tmp_path):
    wt = tmp_path / "ws"
    wt.mkdir()
    (wt / "pnpm-workspace.yaml").write_text("packages:\n  - apps/*\n", encoding="utf-8")
    _write_pkg(wt, dep="vite", script_body="vite")
    spec = pr._detect_frontend(wt, 6210)
    assert spec["cmd"] == "pnpm run dev --host 0.0.0.0 --port 6210"
    assert spec["install_cmd"] == pr._install_command("pnpm")


def test_install_command_variants():
    # --ignore-scripts 跳过根 prepare（pre-commit 等会卡外部网络）；pnpm 关闭自动下载 packageManager 版本
    assert pr._install_command("pnpm") == "pnpm install --prefer-offline --ignore-scripts --reporter=append-only"
    assert pr._install_command("yarn") == "yarn install --prefer-offline --ignore-scripts --non-interactive"
    assert pr._install_command("npm") == "npm install --prefer-offline --no-audit --no-fund --ignore-scripts"
    env = pr.build_preview_env(pr.PreviewSpec("pnpm dev", 6173, "/", {}, ".", "auto"), "ft-1-2-frontend")
    assert env["npm_config_manage_package_manager_versions"] == "false"
    assert env["npm_config_fetch_timeout"] == "20000"
    assert env["npm_config_fetch_retries"] == "1"


# ---------------------------------------------------------------- auto install


async def test_auto_frontend_installs_deps_when_missing(tmp_path, monkeypatch):
    fakebin = tmp_path / "bin"
    _write_fake_pnpm(fakebin, create_bin=True)
    monkeypatch.setenv("PATH", f"{fakebin}:{os.environ.get('PATH', '')}")

    wt = tmp_path / "wt"
    wt.mkdir()
    _write_pkg(wt)
    (wt / "pnpm-lock.yaml").write_text("", encoding="utf-8")
    _write_server(wt / "server.py")

    mgr = pr.PreviewManager(tmp_path / "runner-home")
    data = await mgr.start(thread_id=11, system_id=22, kind="frontend", worktree=wt, system_preview_config={})
    try:
        assert data["status"] == "running", data
        assert data["command"].startswith("pnpm run dev --host 0.0.0.0 --port ")
        assert " -- --host" not in data["command"]
        assert (wt / "node_modules" / ".bin" / "vite").exists()
        install_log = (fakebin / "install.log").read_text(encoding="utf-8")
        assert "install:install --prefer-offline" in install_log
        preview_log = Path(mgr._previews_dir() / "ft-11-22-frontend.log").read_text(encoding="utf-8")
        assert "[preview] $ pnpm install --prefer-offline" in preview_log
        assert "fake pnpm install output" in preview_log
        assert "pnpm run dev --host 0.0.0.0 --port" in preview_log
    finally:
        await mgr.stop(thread_id=11, system_id=22, kind="frontend")


async def test_auto_frontend_skips_install_when_bin_present(tmp_path, monkeypatch):
    fakebin = tmp_path / "bin"
    _write_fake_pnpm(fakebin)
    monkeypatch.setenv("PATH", f"{fakebin}:{os.environ.get('PATH', '')}")

    wt = tmp_path / "wt"
    wt.mkdir()
    _write_pkg(wt)
    (wt / "pnpm-lock.yaml").write_text("", encoding="utf-8")
    (wt / "node_modules" / ".bin").mkdir(parents=True)
    (wt / "node_modules" / ".bin" / "vite").write_text("#!/bin/sh\n", encoding="utf-8")
    _write_server(wt / "server.py")

    mgr = pr.PreviewManager(tmp_path / "runner-home")
    data = await mgr.start(thread_id=12, system_id=22, kind="frontend", worktree=wt, system_preview_config={})
    try:
        assert data["status"] == "running", data
        assert not (fakebin / "install.log").exists()
        preview_log = Path(mgr._previews_dir() / "ft-12-22-frontend.log").read_text(encoding="utf-8")
        assert "pnpm install" not in preview_log
    finally:
        await mgr.stop(thread_id=12, system_id=22, kind="frontend")


async def test_auto_frontend_installs_when_bin_missing(tmp_path, monkeypatch):
    fakebin = tmp_path / "bin"
    _write_fake_pnpm(fakebin)
    monkeypatch.setenv("PATH", f"{fakebin}:{os.environ.get('PATH', '')}")

    wt = tmp_path / "wt"
    wt.mkdir()
    _write_pkg(wt)
    (wt / "pnpm-lock.yaml").write_text("", encoding="utf-8")
    (wt / "node_modules").mkdir()  # node_modules 存在但没有 .bin/vite
    _write_server(wt / "server.py")

    mgr = pr.PreviewManager(tmp_path / "runner-home")
    data = await mgr.start(thread_id=13, system_id=22, kind="frontend", worktree=wt, system_preview_config={})
    try:
        assert data["status"] == "running", data
        assert (fakebin / "install.log").exists()
        assert (wt / "node_modules" / ".bin" / "vite").exists()
    finally:
        await mgr.stop(thread_id=13, system_id=22, kind="frontend")


async def test_auto_install_failure_returns_clear_error_and_log_tail(tmp_path, monkeypatch):
    fakebin = tmp_path / "bin"
    _write_fake_pnpm(fakebin, fail_code=7)
    monkeypatch.setenv("PATH", f"{fakebin}:{os.environ.get('PATH', '')}")

    wt = tmp_path / "wt"
    wt.mkdir()
    _write_pkg(wt)
    (wt / "pnpm-lock.yaml").write_text("", encoding="utf-8")
    _write_server(wt / "server.py")

    mgr = pr.PreviewManager(tmp_path / "runner-home")
    data = await mgr.start(thread_id=14, system_id=22, kind="frontend", worktree=wt, system_preview_config={})
    assert data["status"] == "failed", data
    assert "依赖安装失败" in data["error"] and "exit 7" in data["error"]
    assert "fake install failed boom" in data["log_tail"]
    assert "pnpm install --prefer-offline" in data["log_tail"]
    assert not mgr.running


async def test_auto_install_concurrent_same_worktree_only_once(tmp_path, monkeypatch):
    fakebin = tmp_path / "bin"
    _write_fake_pnpm(fakebin, create_bin=True, sleep_s=0.2)
    monkeypatch.setenv("PATH", f"{fakebin}:{os.environ.get('PATH', '')}")

    wt = tmp_path / "wt"
    wt.mkdir()
    _write_pkg(wt)
    (wt / "pnpm-lock.yaml").write_text("", encoding="utf-8")
    _write_server(wt / "server.py")

    mgr = pr.PreviewManager(tmp_path / "runner-home")
    a = b = None
    try:
        a, b = await asyncio.gather(
            mgr.start(thread_id=15, system_id=22, kind="frontend", worktree=wt, system_preview_config={}),
            mgr.start(thread_id=16, system_id=22, kind="frontend", worktree=wt, system_preview_config={}),
        )
        assert a["status"] == "running", a
        assert b["status"] == "running", b
        assert a["internal_port"] != b["internal_port"]
        lines = (fakebin / "install.log").read_text(encoding="utf-8").strip().splitlines()
        assert len(lines) == 1, lines
    finally:
        await mgr.stop(thread_id=15, system_id=22, kind="frontend")
        await mgr.stop(thread_id=16, system_id=22, kind="frontend")


async def test_custom_preview_config_does_not_auto_install(tmp_path, monkeypatch):
    fakebin = tmp_path / "bin"
    _write_fake_pnpm(fakebin)
    monkeypatch.setenv("PATH", f"{fakebin}:{os.environ.get('PATH', '')}")

    wt = tmp_path / "wt"
    wt.mkdir()
    _write_pkg(wt)
    (wt / "pnpm-lock.yaml").write_text("", encoding="utf-8")
    _write_server(wt / "server.py")
    port = _free_port()

    mgr = pr.PreviewManager(tmp_path / "runner-home")
    data = await mgr.start(
        thread_id=17,
        system_id=22,
        kind="frontend",
        worktree=wt,
        system_preview_config={
            "frontend": {"cmd": f"{sys.executable} server.py", "port": port, "health_path": "/"}
        },
    )
    try:
        assert data["status"] == "running", data
        assert not (fakebin / "install.log").exists()
        assert not (wt / "node_modules").exists()
    finally:
        await mgr.stop(thread_id=17, system_id=22, kind="frontend")


async def test_custom_preview_config_optional_install_cmd(tmp_path):
    wt = tmp_path / "wt"
    wt.mkdir()
    _write_server(wt / "server.py")
    port = _free_port()

    mgr = pr.PreviewManager(tmp_path / "runner-home")
    data = await mgr.start(
        thread_id=18,
        system_id=22,
        kind="frontend",
        worktree=wt,
        system_preview_config={
            "frontend": {
                "cmd": f"{sys.executable} server.py",
                "port": port,
                "health_path": "/",
                "install_cmd": "echo custom-install-ok > custom-install.marker",
            }
        },
    )
    try:
        assert data["status"] == "running", data
        assert (wt / "custom-install.marker").exists()
        preview_log = Path(mgr._previews_dir() / "ft-18-22-frontend.log").read_text(encoding="utf-8")
        assert "custom-install-ok" in preview_log
    finally:
        await mgr.stop(thread_id=18, system_id=22, kind="frontend")


def test_run_install_cmd_timeout_and_log(tmp_path):
    log_path = tmp_path / "previews" / "install.log"
    res = pr.run_install_cmd(
        f"{sys.executable} -c \"import time; print('install-start', flush=True); time.sleep(10)\"",
        tmp_path,
        os.environ.copy(),
        log_path,
        timeout_s=0.3,
    )
    assert res["ok"] is False
    assert res["timed_out"] is True
    assert "超时" in (res["error"] or "")
    text = log_path.read_text(encoding="utf-8")
    assert "install-start" in text
    assert "依赖安装超时" in text


def test_run_install_cmd_cancel_kills_process_group(tmp_path):
    log_path = tmp_path / "previews" / "cancel.log"
    flag = {"cancel": False}
    import threading

    threading.Timer(0.25, lambda: flag.update(cancel=True)).start()
    res = pr.run_install_cmd(
        f"{sys.executable} -c \"import time; print('installing', flush=True); time.sleep(10)\"",
        tmp_path,
        os.environ.copy(),
        log_path,
        timeout_s=10,
        cancel_check=lambda: flag["cancel"],
    )
    assert res["ok"] is False
    assert res["cancelled"] is True
    assert "取消" in (res["error"] or "")
    assert res["elapsed_s"] < 4
    text = log_path.read_text(encoding="utf-8")
    assert "installing" in text
    assert "用户取消依赖安装" in text


async def test_stop_during_install_cancels_quickly(tmp_path, monkeypatch):
    fakebin = tmp_path / "bin"
    _write_fake_pnpm(fakebin, create_bin=True, sleep_s=10)
    monkeypatch.setenv("PATH", f"{fakebin}:{os.environ.get('PATH', '')}")

    wt = tmp_path / "wt"
    wt.mkdir()
    _write_pkg(wt)
    (wt / "pnpm-lock.yaml").write_text("", encoding="utf-8")
    _write_server(wt / "server.py")

    mgr = pr.PreviewManager(tmp_path / "runner-home")
    start_task = asyncio.create_task(
        mgr.start(thread_id=19, system_id=22, kind="frontend", worktree=wt, system_preview_config={})
    )
    await asyncio.sleep(0.6)
    await mgr.stop(thread_id=19, system_id=22, kind="frontend")
    data = await asyncio.wait_for(start_task, timeout=5)
    assert data["status"] == "stopped", data
    assert "取消" in (data.get("error") or "")
    assert not mgr.running
