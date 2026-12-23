"""billion-context (bili) 本地代理：claude 请求先过 127.0.0.1:bili，由代理侧压缩上下文。

接入方式是 bili 的 `/bili/<完整上游 URL>` 纯代理模式：把 claude 的 ANTHROPIC_BASE_URL
改写为 `http://127.0.0.1:<port>/bili/<原上游 URL>`，API key/headers 原样透传，
bili 在 wire 级注入压缩工具，不依赖 native claude 插件，也不改 build_claude_env
（API 侧下发的 payload 与 runner._am_base 推导保持不变）。

数据目录落在 CLAUDE_CONFIG_DIR（持久卷）下的 bili/；VEGA_BILI_DISABLED=1 或 bili
不可用/启动失败时 fail-safe 直连原上游并打日志。
"""

from __future__ import annotations

import contextlib
import http.client
import ipaddress
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from .config import context_window_for, get_settings

log = logging.getLogger("vega.bili")

DEFAULT_PORT = 8787
DEFAULT_START_TIMEOUT = 8.0
_PROXIED_RE = re.compile(r"^https?://[^/]+/bili/https?://", re.I)
_CGNAT = ipaddress.ip_network("100.64.0.0/10")
_LOCAL_SUFFIXES = (".local", ".lan", ".internal", ".localhost")

_PROC: subprocess.Popen | None = None
_LOG_FH = None
_ORIGIN: str | None = None
_UNAVAILABLE_LOGGED = False


def _truthy(raw: str | None) -> bool:
    return (raw or "").strip().lower() in ("1", "true", "yes", "on")


def disabled() -> bool:
    return _truthy(os.environ.get("VEGA_BILI_DISABLED"))


def port() -> int:
    raw = (os.environ.get("VEGA_BILI_PORT") or "").strip()
    try:
        value = int(raw) if raw else DEFAULT_PORT
    except ValueError:
        log.warning("VEGA_BILI_PORT=%r 非法，回退 %s", raw, DEFAULT_PORT)
        return DEFAULT_PORT
    return value if 1 <= value <= 65535 else DEFAULT_PORT


def origin(p: int | None = None) -> str:
    return f"http://127.0.0.1:{p or port()}"


def home(config_dir: str | Path | None = None) -> Path:
    raw = (os.environ.get("VEGA_BILI_HOME") or "").strip()
    if raw:
        return Path(raw).expanduser()
    base = config_dir or os.environ.get("VEGA_CLAUDE_CONFIG_DIR") or "~/.claude-vega"
    return Path(base).expanduser() / "bili"


def provider_keys() -> list[str]:
    """需要登记 model 窗口的上游前缀：AM 网关 + VEGA_BILI_UPSTREAMS（逗号分隔）。"""
    s = get_settings()
    raw = [s.am_base_url, *((os.environ.get("VEGA_BILI_UPSTREAMS") or "").split(","))]
    keys: list[str] = []
    for item in raw:
        key = (item or "").strip().rstrip("/")
        if key and key not in keys:
            keys.append(key)
    return keys


def _known_models() -> dict[str, dict[str, int]]:
    s = get_settings()
    out: dict[str, dict[str, int]] = {}
    for name in [s.am_default_model, *s.claude_model_context_windows]:
        if name:
            out[name] = {
                "context": context_window_for(name),
                "output": s.claude_max_output_tokens,
            }
    return out


def build_config(
    existing: dict | None = None,
    *,
    p: int | None = None,
    upstreams: list[str] | None = None,
) -> dict:
    """生成 bili 配置：保留已有其它字段，只覆盖运行必需项与已知模型的窗口声明。"""
    s = get_settings()
    data = dict(existing or {})
    data["autoUpdate"] = False
    data["advisoryCheck"] = False
    data["host"] = "127.0.0.1"
    data["port"] = p or port()
    data["modelContextLimit"] = s.claude_max_context_tokens
    network = dict(data.get("network") or {})
    network["allowPrivateHttpProviders"] = True
    data["network"] = network
    providers = dict(data.get("providers") or {})
    models = _known_models()
    for raw in (upstreams if upstreams is not None else provider_keys()):
        key = (raw or "").strip().rstrip("/")
        if not key:
            continue
        entry = dict(providers.get(key) or {})
        entry.setdefault("protocol", "anthropic")
        merged = dict(entry.get("models") or {})
        for name, spec in models.items():
            item = dict(merged.get(name) or {})
            item["context"] = spec["context"]
            item["output"] = spec["output"]
            merged[name] = item
        entry["models"] = merged
        providers[key] = entry
    data["providers"] = providers
    return data


def _write_config(path: Path, data: dict) -> bool:
    try:
        if path.is_file():
            old = json.loads(path.read_text(encoding="utf-8"))
            if old == data:
                return False
    except (OSError, ValueError):
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{uuid.uuid4().hex[:8]}")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return True


def health(target: str | int | None = None, *, timeout: float = 1.0) -> dict | None:
    """GET /__bili/health；直连 127.0.0.1，不走 env 代理。"""
    if isinstance(target, str) and target.startswith("http"):
        parts = urlsplit(target)
        host = parts.hostname or "127.0.0.1"
        p = parts.port or DEFAULT_PORT
    else:
        host, p = "127.0.0.1", int(target or port())
    conn = http.client.HTTPConnection(host, p, timeout=timeout)
    try:
        conn.request("GET", "/__bili/health")
        resp = conn.getresponse()
        body = resp.read()
        if resp.status != 200:
            return None
        data = json.loads(body.decode("utf-8", errors="replace"))
        return data if isinstance(data, dict) and data.get("ok") is True else None
    except (OSError, ValueError, http.client.HTTPException):
        return None
    finally:
        conn.close()


def _ip_allowed(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip in _CGNAT:
        return False
    return ip.is_loopback or ip.is_private or ip.is_link_local


def proxyable(upstream: str) -> bool:
    """bili 对明文 http 只接受回环/私网目标；公网与 CGNAT 永不通过，https 不限。"""
    try:
        parts = urlsplit(upstream)
    except ValueError:
        return False
    if parts.scheme == "https":
        return bool(parts.hostname)
    if parts.scheme != "http" or not parts.hostname:
        return False
    host = parts.hostname.lower().rstrip(".")
    if host == "localhost" or host.endswith(".localhost"):
        return True
    if host.endswith(_LOCAL_SUFFIXES):
        return True
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        pass
    else:
        return _ip_allowed(ip)
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(str(info[4][0]).split("%")[0])
        except (ValueError, IndexError):
            continue
        if _ip_allowed(ip):
            return True
    return False


def is_proxied(base: str) -> bool:
    return bool(_PROXIED_RE.match(base or ""))


def proxy_url(upstream: str, proxy_origin: str | None = None) -> str:
    base = (proxy_origin or _ORIGIN or origin()).rstrip("/")
    return f"{base}/bili/{upstream}"


def rewrite_env(env: dict[str, str], *, proxy_origin: str | None = None) -> dict[str, str]:
    """把 env 的 ANTHROPIC_BASE_URL 包进 bili；不可用时保持原值（fail-safe 直连）。

    proxy_origin 仅单测注入；生产路径用 start() 记录的本机 origin 并实时健康检查。
    """
    global _ORIGIN, _UNAVAILABLE_LOGGED
    if disabled():
        return env
    base = (env.get("ANTHROPIC_BASE_URL") or "").strip()
    if not base or is_proxied(base):
        return env
    if not proxyable(base):
        log.info("上游 %s 不是回环/内网 http（或为 CGNAT/公网），跳过 bili 直连", base)
        return env
    target = proxy_origin
    if target is None:
        target = _ORIGIN or origin()
        if health(target, timeout=0.5) is None:
            if not _UNAVAILABLE_LOGGED:
                log.warning("bili 代理不可用（%s 健康检查失败），claude 直连原上游 %s", target, base)
                _UNAVAILABLE_LOGGED = True
            return env
        _ORIGIN = target
    env["ANTHROPIC_BASE_URL"] = proxy_url(base, target)
    return env


def _bili_env(home_dir: Path, cfg_path: Path, p: int) -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        {
            "XDG_CONFIG_HOME": str(home_dir / "config"),
            "XDG_DATA_HOME": str(home_dir / "data"),
            "XDG_CACHE_HOME": str(home_dir / "cache"),
            "XDG_STATE_HOME": str(home_dir / "state"),
            "BILI_CONFIG_FILE": str(cfg_path),
            "ACP_AUTO_UPDATE": "0",
            "BILI_ADVISORY_CHECK": "0",
            "BILI_ALLOW_PRIVATE_HTTP_PROVIDERS": "1",
            "ACP_HOST": "127.0.0.1",
            "ACP_PORT": str(p),
        }
    )
    return env


def _start_timeout() -> float:
    raw = (os.environ.get("VEGA_BILI_START_TIMEOUT") or "").strip()
    try:
        value = float(raw) if raw else DEFAULT_START_TIMEOUT
    except ValueError:
        return DEFAULT_START_TIMEOUT
    return value if value > 0 else DEFAULT_START_TIMEOUT


def _terminate(proc: subprocess.Popen) -> None:
    with contextlib.suppress(OSError):
        proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            proc.kill()
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            proc.wait(timeout=2)
    except OSError:
        pass


def start(config_dir: str | Path | None = None, *, timeout: float | None = None) -> str | None:
    """拉起常驻 bili 代理（或复用已健康的实例）；任何失败只打日志并返回 None。"""
    global _PROC, _LOG_FH, _ORIGIN, _UNAVAILABLE_LOGGED
    if disabled():
        log.info("VEGA_BILI_DISABLED=1，跳过 bili 代理")
        return None
    p = port()
    orig = origin(p)
    if health(orig, timeout=0.5):
        _ORIGIN = orig
        _UNAVAILABLE_LOGGED = False
        log.info("复用已在运行的 bili 代理: %s", orig)
        return orig
    home_dir = home(config_dir)
    cfg_path = home_dir / "config" / "billion-context.json"
    try:
        existing: dict = {}
        if cfg_path.is_file():
            try:
                loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    existing = loaded
            except ValueError:
                log.warning("bili 配置文件解析失败，将重写: %s", cfg_path)
        cfg = build_config(existing, p=p)
        for sub in ("config", "data", "cache", "state"):
            (home_dir / sub).mkdir(parents=True, exist_ok=True)
        _write_config(cfg_path, cfg)
    except OSError as exc:
        log.warning("bili 配置准备失败，回退直连: %s", exc)
        return None
    exe = shutil.which("bili")
    if not exe:
        log.warning("未找到 bili 可执行文件，回退直连原上游")
        return None
    stderr_log = home_dir / "state" / "bili.stderr.log"
    try:
        log_fh = open(stderr_log, "ab")
        proc = subprocess.Popen(
            [
                exe,
                "--host",
                "127.0.0.1",
                "--port",
                str(p),
                "--config",
                str(cfg_path),
                "--no-auto-update",
            ],
            stdin=subprocess.DEVNULL,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            env=_bili_env(home_dir, cfg_path, p),
            start_new_session=True,
        )
    except OSError as exc:
        log.warning("bili 启动失败，回退直连: %s", exc)
        return None
    deadline = time.monotonic() + (timeout if timeout is not None else _start_timeout())
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            log.warning("bili 进程提前退出 rc=%s，回退直连（日志 %s）", proc.returncode, stderr_log)
            with contextlib.suppress(OSError):
                log_fh.close()
            return None
        if health(orig, timeout=0.5):
            _PROC = proc
            _LOG_FH = log_fh
            _ORIGIN = orig
            _UNAVAILABLE_LOGGED = False
            log.info(
                "bili 代理已启动: %s（数据目录 %s，日志 %s）",
                orig,
                home_dir,
                home_dir / "state" / "billion-context" / "bili.log",
            )
            return orig
        time.sleep(0.2)
    log.warning("bili 启动超时，回退直连（日志 %s）", stderr_log)
    _terminate(proc)
    with contextlib.suppress(OSError):
        log_fh.close()
    return None


def stop() -> None:
    """runner 退出时停掉自己拉起的 bili；复用外部实例时不动它。"""
    global _PROC, _LOG_FH, _ORIGIN
    proc, _PROC = _PROC, None
    log_fh, _LOG_FH = _LOG_FH, None
    _ORIGIN = None
    if proc is not None:
        _terminate(proc)
        log.info("bili 代理已停止")
    if log_fh is not None:
        with contextlib.suppress(OSError):
            log_fh.close()
