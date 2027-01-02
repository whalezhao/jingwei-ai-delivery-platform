"""Runner 侧预览进程管理：解析 preview_config / .vega/preview.json / 自动识别，起停 devserver 与后端服务。

约束（方案第 7 节）：
- 只给预览配置的 env + 必要基础环境，绝不透传平台密钥 / 全量 .env；
- setsid 进程组（start_new_session=True），停止时杀整个进程组；
- 每 runner 并发上限 preview_max_concurrent（默认 3），每线程每系统每类最多 1 个；
- runner 启动清理残留 ft-* 预览进程与端口。

进程登记以 VEGA_PREVIEW_TAG=ft-{thread_id}-{system_id}-{kind} 环境变量标记，方便跨进程清理。
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import logging
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from .config import get_settings

log = logging.getLogger("vega.preview")

PREVIEW_ENV_MARKER = "VEGA_PREVIEW_TAG"
BASE_ENV_KEYS = ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "USER", "SHELL", "TERM")
# 常见的 devserver 端口（自动识别时的候选）
FRONTEND_PORTS = (5173, 3000, 8080, 5000, 4200)
BACKEND_PORTS = (8000, 8080, 5000, 3000)
LOG_TAIL_CHARS = 4000
# 自动安装前端依赖的超时（秒）：新 worktree 首次安装可能较慢
INSTALL_TIMEOUT_S = 300.0


@dataclass
class PreviewSpec:
    cmd: str
    port: int
    health_path: str
    env: dict[str, str]
    cwd: str
    source: str  # system / repo / auto
    test_cmd: str | None = None
    start_timeout_s: float = 45.0
    # 自动识别的预览由 runner 分配空闲内部端口（多线程同容器并发）；自定义配置固定用其 port
    auto_port: bool = False
    # 依赖安装命令：auto 自动生成（缺 node_modules/所需 bin 时执行），自定义配置仅显式提供时执行
    install_cmd: str | None = None
    # 启动脚本依赖的可执行文件（如 vite/next），用于判断 node_modules/.bin 是否缺失
    required_bin: str | None = None


@dataclass
class RunningPreview:
    tag: str
    popen: subprocess.Popen
    port: int
    cmd: str
    log_path: Path
    started_at: float = field(default_factory=time.time)


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _as_str_list(cmd) -> str:
    if isinstance(cmd, list):
        return " ".join(str(x) for x in cmd)
    return str(cmd or "").strip()


def _normalize_spec(raw: dict | None, source: str) -> dict | None:
    if not isinstance(raw, dict):
        return None
    cmd = _as_str_list(raw.get("cmd") or raw.get("command"))
    if not cmd:
        return None
    port = raw.get("port")
    try:
        port = int(port) if port is not None else 0
    except (TypeError, ValueError):
        port = 0
    env = raw.get("env")
    if not isinstance(env, dict):
        env = {}
    return {
        "cmd": cmd,
        "port": port,
        "health_path": str(raw.get("health_path") or raw.get("healthPath") or "/"),
        "env": {str(k): str(v) for k, v in env.items()},
        "cwd": str(raw.get("cwd") or "."),
        "test_cmd": _as_str_list(raw.get("test_cmd") or raw.get("testCmd")) or None,
        "install_cmd": _as_str_list(raw.get("install_cmd") or raw.get("installCmd")) or None,
        "start_timeout_s": raw.get("start_timeout_s") or raw.get("startTimeoutS") or 45.0,
        "source": source,
    }


_HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
# 网关自己管理的请求头：配置里的 headers 不允许覆盖
_AUTH_PROTECTED_HEADERS = {"host", "cookie", "content-length"}


def _parse_cookie_string(raw: str, field: str = "cookies") -> dict[str, str]:
    out: dict[str, str] = {}
    for part in raw.split(";"):
        seg = part.strip()
        if not seg:
            continue
        if "=" not in seg:
            raise ValueError(f"{field} 格式非法（应为 name=value; name2=value2）：{seg[:40]}")
        name, val = seg.split("=", 1)
        name, val = name.strip(), val.strip()
        if not name or any(c in name for c in " \t\r\n"):
            raise ValueError(f"{field} 含非法 cookie 名：{name[:40]!r}")
        if "\r" in val or "\n" in val:
            raise ValueError(f"{field} 的 {name} 不能包含换行")
        out[name] = val
    return out


def parse_preview_auth(section: dict | None) -> tuple[dict[str, str], dict[str, str]]:
    """解析 preview_config.frontend/backend 的登录态：headers（键值对象）与 cookies（Cookie 字符串或键值对象）。

    未配置返回空 dict；非法类型/取值抛 ValueError（中文信息），保存校验与预览网关共用。
    """
    if section is None:
        return {}, {}
    if not isinstance(section, dict):
        raise ValueError("frontend/backend 必须是 JSON 对象")
    headers: dict[str, str] = {}
    raw_headers = section.get("headers")
    if raw_headers is not None:
        if not isinstance(raw_headers, dict):
            raise ValueError('headers 必须是字符串键值对象，如 {"Authorization": "Bearer ..."}')
        for key, val in raw_headers.items():
            if not isinstance(key, str) or not _HEADER_NAME_RE.match(key.strip()):
                raise ValueError(f"headers 含非法 header 名：{key!r}")
            name = key.strip()
            lname = name.lower()
            if lname in _AUTH_PROTECTED_HEADERS or lname.startswith("x-forwarded-"):
                raise ValueError(f"headers 不能覆盖网关管理的请求头：{name}")
            if not isinstance(val, str):
                raise ValueError(f"headers.{name} 的值必须是字符串")
            if "\r" in val or "\n" in val:
                raise ValueError(f"headers.{name} 的值不能包含换行")
            headers[name] = val
    cookies: dict[str, str] = {}
    raw_cookies = section.get("cookies")
    if raw_cookies is not None:
        if isinstance(raw_cookies, str):
            cookies = _parse_cookie_string(raw_cookies)
        elif isinstance(raw_cookies, dict):
            for key, val in raw_cookies.items():
                if not isinstance(key, str) or not key.strip() or any(c in key for c in "=; \t\r\n"):
                    raise ValueError(f"cookies 含非法 cookie 名：{key!r}")
                if not isinstance(val, str):
                    raise ValueError(f"cookies.{key} 的值必须是字符串")
                if any(c in val for c in ";\r\n"):
                    raise ValueError(f"cookies.{key} 的值不能包含分号或换行")
                cookies[key.strip()] = val
        else:
            raise ValueError("cookies 必须是原始 Cookie 字符串或字符串键值对象")
    return headers, cookies


def preview_auth_for(config, kind: str) -> tuple[dict[str, str], dict[str, str]]:
    """从 preview_config 取某类预览（frontend/backend）的登录态配置；其它类型或无配置为空。"""
    if not isinstance(config, dict) or kind not in ("frontend", "backend"):
        return {}, {}
    return parse_preview_auth(config.get(kind))


def validate_preview_config(config) -> None:
    """保存系统前校验 preview_config（headers/cookies 类型与取值）；非法抛 ValueError。"""
    if config is None:
        return
    if not isinstance(config, dict):
        raise ValueError("预览配置必须是 JSON 对象或留空")
    for kind in ("frontend", "backend"):
        section = config.get(kind)
        if section is None:
            continue
        if not isinstance(section, dict):
            raise ValueError(f"预览配置的 {kind} 必须是 JSON 对象")
        parse_preview_auth(section)


def _package_manager(wt: Path) -> tuple[str, str | None]:
    if (wt / "pnpm-lock.yaml").exists():
        return "pnpm", "pnpm-lock.yaml"
    if (wt / "pnpm-workspace.yaml").exists():
        return "pnpm", "pnpm-workspace.yaml"
    if (wt / "yarn.lock").exists():
        return "yarn", "yarn.lock"
    if (wt / "package-lock.json").exists():
        return "npm", "package-lock.json"
    return "pnpm" if shutil.which("pnpm") else "npm", None


def _install_command(pm: str) -> str:
    # --ignore-scripts：跳过仓库根的 prepare（如 pre-commit install/autoupdate，容器里会卡在外部网络）；
    # pnpm 10 默认也跳过依赖构建脚本，这里不会改变依赖安装结果
    if pm == "pnpm":
        return "pnpm install --prefer-offline --ignore-scripts --reporter=append-only"
    if pm == "yarn":
        return "yarn install --prefer-offline --ignore-scripts --non-interactive"
    return "npm install --prefer-offline --no-audit --no-fund --ignore-scripts"


def _run_script_command(pm: str, script: str) -> str:
    return f"{pm} run {script}"


def _script_required_bin(script_body: object, deps: dict | None = None) -> str | None:
    """从 package.json script 推断入口可执行文件（vite/next 等），用于检查 node_modules/.bin。"""
    if not isinstance(script_body, str) or not script_body.strip():
        return None
    try:
        tokens = shlex.split(script_body, posix=True)
    except ValueError:
        tokens = script_body.split()
    skip_cmds = {
        "node", "sh", "bash", "zsh", "deno", "npm", "pnpm", "yarn", "npx", "bun",
        "env", "cross-env", "exec", "command",
    }
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in ("env", "cross-env"):
            i += 1
            continue
        if "=" in tok and not tok.startswith("-"):
            name = tok.split("=", 1)[0].replace("_", "")
            if name.isalnum():
                i += 1
                continue
        break
    if i >= len(tokens):
        return None
    cmd = tokens[i]
    if cmd in skip_cmds or "/" in cmd or "$" in cmd or cmd.startswith("-"):
        return None
    if deps is not None and cmd not in deps:
        return None
    return cmd


def _detect_frontend(wt: Path, port: int | None = None) -> dict | None:
    pkg = _read_json(wt / "package.json")
    if not pkg:
        return None
    scripts = pkg.get("scripts") if isinstance(pkg.get("scripts"), dict) else {}
    script = None
    for name in ("dev", "start", "serve"):
        val = scripts.get(name)
        if isinstance(val, str) and val.strip() and "placeholder" not in val.lower():
            script = name
            break
    if not script:
        return None
    pm, _lock = _package_manager(wt)
    deps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})}
    default_port = (
        FRONTEND_PORTS[0]
        if "vite" in deps
        else 3000
        if ("next" in deps or "react-scripts" in deps)
        else 5173
    )
    port = int(port or default_port)
    base = _run_script_command(pm, script)
    # pnpm/yarn 的 script 参数直接转发（不需要 --）；npm 需要 -- 才把参数传给脚本
    # Vite/Next：显式绑定 0.0.0.0 与端口，网关才能从另一个容器访问；其它脚本用 env PORT
    passthrough = " --" if pm == "npm" else ""
    if "vite" in deps:
        cmd = f"{base}{passthrough} --host 0.0.0.0 --port {port}"
    elif "next" in deps:
        cmd = f"{base}{passthrough} -H 0.0.0.0 -p {port}"
    else:
        cmd = base
    return {
        "cmd": cmd,
        "port": port,
        "health_path": "/",
        "env": {},
        "cwd": ".",
        "test_cmd": _as_str_list(scripts.get("test")) or None,
        "start_timeout_s": 60.0,
        "source": "auto",
        "auto_port": True,
        "install_cmd": _install_command(pm),
        "required_bin": _script_required_bin(scripts.get(script), deps),
    }


def _has_fastapi_entry(path: Path) -> bool:
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    return "FastAPI(" in text or "fastapi" in text.lower()


def _detect_backend(wt: Path, port: int | None = None) -> dict | None:
    # 1) Python FastAPI 常见入口
    for rel, mod in (("app/main.py", "app.main:app"), ("main.py", "main:app"), ("src/main.py", "src.main:app")):
        p = wt / rel
        if p.is_file() and _has_fastapi_entry(p):
            pnum = int(port or BACKEND_PORTS[0])
            py = "python" if shutil.which("python") else "python3"
            return {
                "cmd": f"{py} -m uvicorn {mod} --host 0.0.0.0 --port {pnum}",
                "port": pnum,
                "health_path": "/",
                "env": {},
                "cwd": ".",
                "start_timeout_s": 45.0,
                "source": "auto",
                "auto_port": True,
            }
    # 2) Django
    if (wt / "manage.py").is_file():
        pnum = int(port or 8000)
        return {
            "cmd": f"python manage.py runserver 0.0.0.0:{pnum} --noreload",
            "port": pnum,
            "health_path": "/",
            "env": {},
            "cwd": ".",
            "start_timeout_s": 45.0,
            "source": "auto",
            "auto_port": True,
        }
    # 3) Maven Spring Boot
    if (wt / "pom.xml").is_file() and (shutil.which("mvn") or (wt / "mvnw").is_file()):
        mvn = "./mvnw" if (wt / "mvnw").is_file() else "mvn"
        pnum = int(port or 8080)
        return {
            "cmd": (
                f"{mvn} -q spring-boot:run "
                f"-Dspring-boot.run.arguments='--server.address=0.0.0.0 --server.port={pnum}'"
            ),
            "port": pnum,
            "health_path": "/",
            "env": {"SERVER_PORT": str(pnum)},
            "cwd": ".",
            "start_timeout_s": 120.0,
            "source": "auto",
            "auto_port": True,
        }
    # 4) package.json 后端脚本（start/serve）
    pkg = _read_json(wt / "package.json")
    if pkg and isinstance(pkg.get("scripts"), dict):
        scripts = pkg["scripts"]
        bdeps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})}
        for name in ("start", "serve"):
            val = scripts.get(name)
            if isinstance(val, str) and val.strip() and "placeholder" not in val.lower():
                pm, _ = _package_manager(wt)
                cmd = _run_script_command(pm, name)
                pnum = int(port or 3000)
                return {
                    "cmd": cmd,
                    "port": pnum,
                    "health_path": "/",
                    "env": {},
                    "cwd": ".",
                    "test_cmd": _as_str_list(scripts.get("test")) or None,
                    "start_timeout_s": 60.0,
                    "source": "auto",
                    "auto_port": True,
                    "install_cmd": _install_command(pm),
                    "required_bin": _script_required_bin(val, bdeps),
                }
    return None


def resolve_preview_spec(
    worktree: Path,
    kind: str,
    system_preview_config: dict | None = None,
    *,
    port_override: int | None = None,
) -> PreviewSpec:
    """配置来源优先级：system.preview_config > 仓库 .vega/preview.json > 自动识别。

    自动识别返回 auto_port=True；PreviewManager 会先分配空闲内部端口再带 port_override 重建命令。
    自定义配置（system/repo）忽略 port_override，仍按配置里的 port 启动。
    """
    if kind not in ("frontend", "backend"):
        raise RuntimeError(f"未知预览类型 {kind}")
    sys_cfg = system_preview_config if isinstance(system_preview_config, dict) else {}
    repo_cfg = _read_json(worktree / ".vega" / "preview.json") or {}
    sys_section = _normalize_spec(sys_cfg.get(kind), "system")
    repo_section = _normalize_spec(repo_cfg.get(kind), "repo")
    chosen = sys_section or repo_section
    if chosen is not None:
        # test_cmd 顶层兜底
        if not chosen.get("test_cmd"):
            test_cmd = _as_str_list(
                sys_cfg.get("test_cmd") or repo_cfg.get("test_cmd") or (sys_cfg.get(kind) or {}).get("test_cmd") or (repo_cfg.get(kind) or {}).get("test_cmd")
            )
            chosen["test_cmd"] = test_cmd or None
        raw = chosen
    else:
        raw = (
            _detect_frontend(worktree, port_override)
            if kind == "frontend"
            else _detect_backend(worktree, port_override)
        )
        if raw is None:
            raise RuntimeError(
                f"无法识别{'前端' if kind == 'frontend' else '后端'}预览命令："
                "未在系统管理配置 preview_config，仓库也没有 .vega/preview.json，"
                "自动识别（package.json dev/start/serve、FastAPI/Django/Maven 入口）失败。"
                "请补全预览配置后重试。"
            )
        # 顶层 test_cmd 覆盖自动识别
        test_cmd = _as_str_list(sys_cfg.get("test_cmd") or repo_cfg.get("test_cmd"))
        if test_cmd:
            raw["test_cmd"] = test_cmd
    port = int(raw.get("port") or 0)
    if port <= 0:
        raise RuntimeError("预览配置缺少有效 port")
    if port > 65535:
        raise RuntimeError(f"预览端口非法：{port}")
    return PreviewSpec(
        cmd=str(raw["cmd"]),
        port=port,
        health_path=str(raw.get("health_path") or "/"),
        env=dict(raw.get("env") or {}),
        cwd=str(raw.get("cwd") or "."),
        source=str(raw.get("source") or "system"),
        test_cmd=raw.get("test_cmd"),
        start_timeout_s=float(raw.get("start_timeout_s") or 45.0),
        auto_port=bool(raw.get("auto_port") or raw.get("source") == "auto"),
        install_cmd=str(raw.get("install_cmd")) if raw.get("install_cmd") else None,
        required_bin=str(raw.get("required_bin")) if raw.get("required_bin") else None,
    )


def resolve_test_cmd(
    worktree: Path, system_preview_config: dict | None = None
) -> str | None:
    """取微调回合要跑的 test_cmd：系统 preview_config.test_cmd > 仓库 .vega/preview.json > package.json scripts.test。"""
    sys_cfg = system_preview_config if isinstance(system_preview_config, dict) else {}
    repo_cfg = _read_json(worktree / ".vega" / "preview.json") or {}
    cmd = _as_str_list(sys_cfg.get("test_cmd") or repo_cfg.get("test_cmd"))
    if cmd:
        return cmd
    for kind in ("frontend", "backend"):
        sec = sys_cfg.get(kind) if isinstance(sys_cfg.get(kind), dict) else {}
        val = _as_str_list(sec.get("test_cmd"))
        if val:
            return val
        rsec = repo_cfg.get(kind) if isinstance(repo_cfg.get(kind), dict) else {}
        val = _as_str_list(rsec.get("test_cmd"))
        if val:
            return val
    pkg = _read_json(worktree / "package.json")
    if pkg and isinstance(pkg.get("scripts"), dict):
        t = pkg["scripts"].get("test")
        if isinstance(t, str) and t.strip() and "no test specified" not in t.lower():
            pm, _ = _package_manager(worktree)
            return f"{pm} test" if pm != "npm" else "npm test"
    return None


def build_preview_env(spec: PreviewSpec, tag: str) -> dict[str, str]:
    """只传必要基础环境 + preview_config.env；绝不透传平台密钥 / 全量 .env。"""
    env: dict[str, str] = {}
    for key in BASE_ENV_KEYS:
        val = os.environ.get(key)
        if val:
            env[key] = val
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    env["PORT"] = str(spec.port)
    env["HOST"] = "0.0.0.0"
    env["BROWSER"] = "none"
    env["CI"] = "1"
    env[PREVIEW_ENV_MARKER] = tag
    # 禁止 pnpm 按 packageManager 字段自动下载指定版本（内网源不可达时会卡在下载 pnpm 本身）
    env["npm_config_manage_package_manager_versions"] = "false"
    # 每个请求短超时 + 少重试：内网源不可达时快速失败并给出可读错误，不干等到安装超时
    env.setdefault("npm_config_fetch_timeout", "20000")
    env.setdefault("npm_config_fetch_retries", "1")
    # Vite 6 host 检查：Gateway 以容器内 service 名反代时默认 Host（runner）会被 403；
    # 把反代主机加入白名单（用户可在 preview_config.env 覆盖）。
    runner_host = (get_settings().preview_runner_host or "").strip()
    if runner_host:
        env.setdefault("__VITE_ADDITIONAL_SERVER_ALLOWED_HOSTS", runner_host)
    env.update(spec.env)
    # 防护：平台密钥类变量即使误写进 preview_config.env 也不下发
    for k in list(env):
        if k.upper() in (
            "VEGA_SECRET_KEY",
            "VEGA_RUNNER_TOKEN",
            "DATABASE_URL",
            "VEGA_DATABASE_URL",
            "ENVIRONMENT_SECRET_KEY",
        ) or k.upper().startswith(("ANTHROPIC_", "VEGA_")):
            if k != PREVIEW_ENV_MARKER:
                env.pop(k, None)
    return env


def tail_file(path: Path, limit: int = LOG_TAIL_CHARS) -> str:
    try:
        data = path.read_bytes()
    except OSError:
        return ""
    if len(data) > limit:
        data = data[-limit:]
    return data.decode("utf-8", errors="replace")


def _port_open(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex((host, port)) == 0


def port_in_use(port: int) -> bool:
    return _port_open(port)


def _port_bindable(port: int) -> bool:
    """真实探测端口在本机是否可绑定（避免仅靠 connect 漏掉已绑定未监听/竞态）。"""
    if port < 1024 or port > 65535:
        return False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("0.0.0.0", port))
        except OSError:
            return False
    return True


def allocate_free_port(preferred: int, used: set[int] | None = None) -> int:
    """为自动识别预览分配空闲内部端口：从 preferred 起顺序探测，避开已占用端口与 OS 占用。"""
    used = used or set()
    start = max(1024, int(preferred or 0))
    for port in range(start, min(65535, start + 200) + 1):
        if port in used:
            continue
        if _port_bindable(port):
            return port
    for _ in range(100):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("0.0.0.0", 0))
            port = int(s.getsockname()[1])
        if port not in used and _port_bindable(port):
            return port
    raise RuntimeError("无法分配空闲预览内部端口")


def kill_process_group(proc: subprocess.Popen | None, pid: int | None = None) -> None:
    """杀 setsid 进程组（先 TERM 后 KILL）。"""
    target_pid = proc.pid if proc is not None else pid
    if not target_pid:
        return
    try:
        pgid = os.getpgid(target_pid)
    except (ProcessLookupError, PermissionError):
        pgid = target_pid
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pgid, signal.SIGTERM)
    if proc is not None:
        try:
            proc.wait(timeout=5)
            return
        except subprocess.TimeoutExpired:
            pass
    else:
        time.sleep(1.0)
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pgid, signal.SIGKILL)
    if proc is not None:
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=3)


def cleanup_stale_previews() -> list[int]:
    """runner 启动清理残留 ft-* 预览进程（按 VEGA_PREVIEW_TAG 环境变量识别）。"""
    killed: list[int] = []
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return killed
    me = os.getpid()
    for p in proc_root.iterdir():
        if not p.name.isdigit():
            continue
        pid = int(p.name)
        if pid == me:
            continue
        try:
            env_raw = (p / "environ").read_bytes()
        except OSError:
            continue
        marker = None
        for item in env_raw.split(b"\0"):
            if item.startswith(f"{PREVIEW_ENV_MARKER}=".encode()):
                marker = item.split(b"=", 1)[1].decode("utf-8", errors="ignore")
                break
        if not marker or not marker.startswith("ft-"):
            continue
        # 只杀整个进程组的组长（进程组内其它进程随组一起退出）
        try:
            if os.getpgid(pid) != pid:
                continue
        except (ProcessLookupError, PermissionError):
            continue
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pid, signal.SIGTERM)
            killed.append(pid)
    if killed:
        time.sleep(0.5)
        for pid in killed:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(pid, signal.SIGKILL)
        log.info("cleaned stale preview process groups: %s", killed)
    return killed


def stop_by_tag(tag: str) -> list[int]:
    killed: list[int] = []
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return killed
    me = os.getpid()
    for p in proc_root.iterdir():
        if not p.name.isdigit():
            continue
        pid = int(p.name)
        if pid == me:
            continue
        try:
            env_raw = (p / "environ").read_bytes()
        except OSError:
            continue
        if f"{PREVIEW_ENV_MARKER}={tag}".encode() not in env_raw.split(b"\0"):
            continue
        try:
            pgid = os.getpgid(pid)
        except (ProcessLookupError, PermissionError):
            continue
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pgid, signal.SIGTERM)
        killed.append(pid)
    if killed:
        time.sleep(0.6)
        for pid in killed:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(os.getpgid(pid), signal.SIGKILL)
    return killed


def _dependency_roots(cwd: Path, worktree: Path) -> list[Path]:
    roots = [cwd]
    if worktree != cwd:
        roots.append(worktree)
    return roots


def _needs_dependency_install(spec: PreviewSpec, cwd: Path, worktree: Path) -> bool:
    """自动识别的前端项目：缺 node_modules 或 node_modules/.bin/<所需 bin> 时需要安装。"""
    roots = _dependency_roots(cwd, worktree)
    nm_dirs = [r / "node_modules" for r in roots if (r / "node_modules").is_dir()]
    if not nm_dirs:
        return True
    if spec.required_bin:
        return not any((d / ".bin" / spec.required_bin).exists() for d in nm_dirs)
    return False


def _install_fingerprint(cwd: Path, worktree: Path) -> str:
    """包清单/锁文件指纹：清单变化后允许重新安装，未变化时复用已安装标记。"""
    parts: list[str] = []
    names = ("package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml", "yarn.lock", "package-lock.json")
    for root in _dependency_roots(cwd, worktree):
        for name in names:
            p = root / name
            try:
                st = p.stat()
            except OSError:
                continue
            parts.append(f"{p}:{st.st_mtime_ns}:{st.st_size}")
    return "|".join(parts)


def run_install_cmd(
    cmd: str,
    cwd: Path,
    env: dict[str, str],
    log_path: Path,
    timeout_s: float | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> dict:
    """执行依赖安装，stdout/stderr 追加写入预览日志；不抛异常。

    cancel_check 每 0.2s 轮询一次：用户取消预览/停止时杀进程组并返回 cancelled=True。
    """
    if timeout_s is None:
        timeout_s = float(get_settings().preview_install_timeout_s)
    started = time.monotonic()
    timed_out = False
    cancelled = False
    exit_code = -1
    spawn_error: str | None = None
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "ab") as logf:
        logf.write(f"\n[preview] $ {cmd}\n".encode("utf-8", errors="replace"))
        logf.flush()
        try:
            proc = subprocess.Popen(
                cmd,
                shell=True,
                cwd=str(cwd),
                env=env,
                stdout=logf,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
        except Exception as e:  # noqa: BLE001
            spawn_error = f"依赖安装进程启动失败：{e}"
            logf.write(f"\n[preview] {spawn_error}\n".encode("utf-8", errors="replace"))
            logf.flush()
        else:
            deadline = time.monotonic() + max(0.1, timeout_s)
            while True:
                code = proc.poll()
                if code is not None:
                    exit_code = code
                    break
                if cancel_check is not None and cancel_check():
                    cancelled = True
                    kill_process_group(proc)
                    exit_code = proc.returncode if proc.returncode is not None else -1
                    logf.write("\n[preview] 用户取消依赖安装\n".encode("utf-8", errors="replace"))
                    logf.flush()
                    break
                if time.monotonic() >= deadline:
                    timed_out = True
                    kill_process_group(proc)
                    exit_code = proc.returncode if proc.returncode is not None else -1
                    logf.write(
                        f"\n[preview] 依赖安装超时（{timeout_s:.0f}s）\n".encode("utf-8", errors="replace")
                    )
                    logf.flush()
                    break
                time.sleep(0.2)
    elapsed = round(time.monotonic() - started, 1)
    error = None
    if spawn_error:
        error = spawn_error
    elif cancelled:
        error = "依赖安装已取消"
    elif timed_out:
        error = f"依赖安装超时（{timeout_s:.0f}s）：{cmd}"
    elif exit_code != 0:
        error = f"依赖安装失败（exit {exit_code}）：{cmd}"
    return {
        "cmd": cmd,
        "ok": error is None,
        "exit_code": exit_code,
        "timed_out": timed_out,
        "cancelled": cancelled,
        "elapsed_s": elapsed,
        "error": error,
    }


class PreviewManager:
    """单个 Runner 进程内的预览进程表与启动/停止/健康检查。"""

    def __init__(self, workdir: Path) -> None:
        self.workdir = workdir
        self.running: dict[str, RunningPreview] = {}
        self._lock = asyncio.Lock()
        # 同 worktree 安装串行化 + 成功安装指纹标记，避免并发/重复安装
        self._install_locks: dict[str, asyncio.Lock] = {}
        self._install_markers: dict[str, str] = {}
        # 用户在 starting 阶段停止：通知安装线程杀子进程并尽快退出
        self._cancelled: set[str] = set()

    def _previews_dir(self) -> Path:
        d = self.workdir / "previews"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _prune_dead(self) -> None:
        for tag, rp in list(self.running.items()):
            if rp.popen.poll() is not None:
                self.running.pop(tag, None)

    async def _ensure_dependencies(
        self,
        *,
        spec: PreviewSpec,
        cwd: Path,
        worktree: Path,
        log_path: Path,
        tag: str,
        progress: Callable[[str, dict], Awaitable[None]] | None = None,
    ) -> tuple[dict | None, bool]:
        """启动前按需安装依赖；返回 (失败结果 | None, 本次是否实际执行了安装)。"""
        cmd = spec.install_cmd
        if not cmd:
            return None, False
        key = str(worktree.resolve())
        lock = self._install_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._install_locks[key] = lock
        async with lock:
            fingerprint = _install_fingerprint(cwd, worktree)
            if spec.source == "auto":
                # 锁内二次检查：并发启动同一 worktree 时只有第一个真正安装
                if fingerprint and self._install_markers.get(key) == fingerprint:
                    return None, False
                if not _needs_dependency_install(spec, cwd, worktree):
                    return None, False
            log_path.parent.mkdir(parents=True, exist_ok=True)
            # 清空旧日志，安装输出与后续 devserver 输出写入同一文件
            log_path.write_bytes(b"")
            if progress is not None:
                await progress("install", {"command": cmd, "log_tail": ""})
            env = build_preview_env(spec, tag)
            install_task = asyncio.create_task(
                asyncio.to_thread(
                    run_install_cmd,
                    cmd,
                    cwd,
                    env,
                    log_path,
                    float(get_settings().preview_install_timeout_s),
                    lambda: tag in self._cancelled,
                )
            )
            install_task.add_done_callback(
                lambda t: None if t.cancelled() else t.exception()
            )
            try:
                while not install_task.done():
                    # 每 2s 上报一次日志尾部，UI 能看到安装进展；同时续约任务租约
                    await asyncio.wait({install_task}, timeout=2.0)
                    if not install_task.done() and progress is not None:
                        await progress("install", {"command": cmd, "log_tail": tail_file(log_path)})
                result = install_task.result()
            except asyncio.CancelledError:
                # 启动任务被取消：通知安装线程杀掉进程组后退出
                self._cancelled.add(tag)
                raise
            if result.get("cancelled"):
                return (
                    {
                        "status": "stopped",
                        "error": "预览启动已取消",
                        "command": cmd,
                        "log_tail": tail_file(log_path),
                    },
                    True,
                )
            if not result.get("ok"):
                return (
                    {
                        "status": "failed",
                        "error": result.get("error") or f"依赖安装失败：{cmd}",
                        "command": cmd,
                        "log_tail": tail_file(log_path),
                    },
                    True,
                )
            if spec.source == "auto" and fingerprint and _needs_dependency_install(spec, cwd, worktree):
                # 安装命令成功但文件系统仍未满足（例如测试桩/非标准包布局）：记录标记避免重复安装
                self._install_markers[key] = fingerprint
            return None, True

    async def start(
        self,
        *,
        thread_id: int,
        system_id: int,
        kind: str,
        worktree: Path,
        system_preview_config: dict | None,
        on_progress: Callable[[str, dict], Awaitable[None]] | None = None,
    ) -> dict:
        tag = f"ft-{thread_id}-{system_id}-{kind}"

        async def progress(phase: str, extra: dict) -> None:
            if on_progress is None:
                return
            with contextlib.suppress(Exception):
                await on_progress(phase, extra)

        if tag in self._cancelled:
            # 上次停止留下的取消标记：新一次启动从头开始，不继承旧标记
            self._cancelled.discard(tag)
        try:
            prelim = resolve_preview_spec(worktree, kind, system_preview_config)
        except Exception as e:  # noqa: BLE001
            return {"status": "failed", "error": str(e), "log_tail": ""}
        prelim_cwd = worktree / prelim.cwd if prelim.cwd and prelim.cwd != "." else worktree
        if not prelim_cwd.is_dir():
            return {
                "status": "failed",
                "error": f"预览 cwd 不存在：{prelim.cwd}",
                "command": prelim.cmd,
                "log_tail": "",
            }
        log_path = self._previews_dir() / f"{tag}.log"
        did_install = False
        if prelim.install_cmd:
            # 满额时不做无谓安装；安装本身在锁外执行，不阻塞其他预览 stop/start
            async with self._lock:
                self._prune_dead()
                limit = get_settings().preview_max_concurrent
                if tag not in self.running and len(self.running) >= limit:
                    return {
                        "status": "failed",
                        "error": f"预览并发已达上限（每 runner 最多 {limit} 个），请先停止其他预览",
                        "log_tail": "",
                    }
            failure, did_install = await self._ensure_dependencies(
                spec=prelim,
                cwd=prelim_cwd,
                worktree=worktree,
                log_path=log_path,
                tag=tag,
                progress=progress,
            )
            if failure is not None:
                self._cancelled.discard(tag)
                return failure
            if tag in self._cancelled:
                self._cancelled.discard(tag)
                return {
                    "status": "stopped",
                    "error": "预览启动已取消",
                    "log_tail": tail_file(log_path),
                }
        async with self._lock:
            self._prune_dead()
            if tag in self.running:
                old = self.running.pop(tag)
                kill_process_group(old.popen)
                with contextlib.suppress(Exception):
                    (worktree / ".git").exists()  # no-op
            limit = get_settings().preview_max_concurrent
            if len(self.running) >= limit:
                return {
                    "status": "failed",
                    "error": f"预览并发已达上限（每 runner 最多 {limit} 个），请先停止其他预览",
                    "log_tail": "",
                }
            try:
                spec = resolve_preview_spec(worktree, kind, system_preview_config)
                if spec.auto_port:
                    used_ports = {rp.port for rp in self.running.values()}
                    try:
                        port = allocate_free_port(spec.port, used_ports)
                    except RuntimeError as e:
                        return {"status": "failed", "error": str(e), "log_tail": ""}
                    spec = resolve_preview_spec(
                        worktree, kind, system_preview_config, port_override=port
                    )
            except Exception as e:  # noqa: BLE001
                return {"status": "failed", "error": str(e), "log_tail": ""}
            cwd = worktree / spec.cwd if spec.cwd and spec.cwd != "." else worktree
            if not cwd.is_dir():
                return {
                    "status": "failed",
                    "error": f"预览 cwd 不存在：{spec.cwd}",
                    "command": spec.cmd,
                    "log_tail": "",
                }
            if port_in_use(spec.port):
                return {
                    "status": "failed",
                    "error": f"预览端口 {spec.port} 已被占用（可能残留旧进程或其他预览）",
                    "command": spec.cmd,
                    "log_tail": "",
                }
            env = build_preview_env(spec, tag)
            try:
                if did_install:
                    logf = open(log_path, "ab")
                    logf.write(f"\n[preview] $ {spec.cmd}\n".encode("utf-8", errors="replace"))
                    logf.flush()
                else:
                    logf = open(log_path, "wb")
                proc = subprocess.Popen(
                    spec.cmd,
                    shell=True,
                    cwd=str(cwd),
                    env=env,
                    stdout=logf,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    start_new_session=True,
                )
                logf.close()
            except Exception as e:  # noqa: BLE001
                return {
                    "status": "failed",
                    "error": f"预览进程启动失败：{e}",
                    "command": spec.cmd,
                    "log_tail": tail_file(log_path),
                }
            rp = RunningPreview(tag=tag, popen=proc, port=spec.port, cmd=spec.cmd, log_path=log_path)
            self.running[tag] = rp
        await progress("start", {"command": spec.cmd, "log_tail": tail_file(log_path)})
        # 健康检查在锁外等待，避免阻塞其他预览起停
        ok, err = await asyncio.to_thread(self._wait_healthy, rp, spec)
        self._cancelled.discard(tag)
        if not ok:
            kill_process_group(rp.popen)
            self.running.pop(tag, None)
            return {
                "status": "failed",
                "error": err,
                "command": spec.cmd,
                "log_tail": tail_file(log_path),
            }
        return {
            "status": "running",
            "internal_port": spec.port,
            "command": spec.cmd,
            "config_source": spec.source,
            "test_cmd": spec.test_cmd,
            "log_tail": tail_file(log_path),
        }

    @staticmethod
    def _wait_healthy(rp: RunningPreview, spec: PreviewSpec) -> tuple[bool, str]:
        deadline = time.monotonic() + max(5.0, spec.start_timeout_s)
        last_err = ""
        while time.monotonic() < deadline:
            code = rp.popen.poll()
            if code is not None:
                return False, f"预览进程提前退出（exit {code}）"
            if spec.health_path:
                try:
                    r = httpx.get(
                        f"http://127.0.0.1:{rp.port}{spec.health_path}",
                        timeout=1.5,
                        follow_redirects=False,
                        trust_env=False,
                    )
                    if r.status_code < 500:
                        return True, ""
                    last_err = f"健康检查 HTTP {r.status_code}"
                except Exception as e:  # noqa: BLE001
                    last_err = str(e)
            elif _port_open(rp.port):
                return True, ""
            time.sleep(0.5)
        return False, f"健康检查超时（{spec.start_timeout_s:.0f}s，端口 {rp.port}）：{last_err}"

    async def stop(self, *, thread_id: int, system_id: int, kind: str) -> dict:
        tag = f"ft-{thread_id}-{system_id}-{kind}"
        # 标记取消：安装线程轮询到后立即杀子进程（starting 阶段停止不必等 300s 超时）
        self._cancelled.add(tag)
        async with self._lock:
            rp = self.running.pop(tag, None)
        if rp is not None:
            await asyncio.to_thread(kill_process_group, rp.popen)
        else:
            # runner 重启后内存表为空：按环境变量标记兜底清理
            await asyncio.to_thread(stop_by_tag, tag)
        return {"status": "stopped", "tag": tag}

    async def stop_all(self) -> None:
        for tag, rp in list(self.running.items()):
            await asyncio.to_thread(kill_process_group, rp.popen)
            self.running.pop(tag, None)
        await asyncio.to_thread(cleanup_stale_previews)


def run_test_cmd(cmd: str, cwd: Path, env: dict[str, str], timeout_s: float = 600.0) -> dict:
    """在微调 worktree 跑 test_cmd，返回摘要（不抛异常）。"""
    started = time.monotonic()
    try:
        r = subprocess.run(
            cmd,
            shell=True,
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
        out = (r.stdout or "") + ("\n" + r.stderr if r.stderr else "")
        ok = r.returncode == 0
        exit_code = r.returncode
    except subprocess.TimeoutExpired as e:
        out = ((e.stdout or "") if isinstance(e.stdout, str) else "") + "\n测试执行超时"
        ok = False
        exit_code = -1
    except Exception as e:  # noqa: BLE001
        out = f"测试执行异常：{e}"
        ok = False
        exit_code = -1
    elapsed = round(time.monotonic() - started, 1)
    lines = [line for line in out.strip().splitlines() if line.strip()]
    summary = "\n".join(lines[-8:])[-1500:]
    return {
        "cmd": cmd,
        "ok": ok,
        "exit_code": exit_code,
        "elapsed_s": elapsed,
        "summary": summary,
        "output_tail": out[-4000:],
    }
