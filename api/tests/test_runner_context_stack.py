"""runner 上下文三件套（bili 代理 / context-mode / RTK hook）单测。"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from vega import bili, claude
from vega import runner as runner_mod
from vega.config import context_window_for, get_settings


class _R:  # subprocess.run 的假返回值
    def __init__(self, rc: int = 0, out: str = "") -> None:
        self.returncode = rc
        self.stdout = out
        self.stderr = ""


def _fresh_bili(monkeypatch) -> None:
    monkeypatch.delenv("VEGA_BILI_DISABLED", raising=False)
    monkeypatch.setattr(bili, "_PROC", None)
    monkeypatch.setattr(bili, "_LOG_FH", None)
    monkeypatch.setattr(bili, "_ORIGIN", None)
    monkeypatch.setattr(bili, "_UNAVAILABLE_LOGGED", False)


# ---------- bili URL 改写 / 多上游 / 开关回退 ----------


def test_bili_rewrite_env_wraps_upstream_and_preserves_credentials(monkeypatch):
    _fresh_bili(monkeypatch)
    env = {
        "ANTHROPIC_BASE_URL": "http://127.0.0.1:8096/claude-code/default",
        "ANTHROPIC_API_KEY": "sk-test",
        "ANTHROPIC_AUTH_TOKEN": "sk-test",
        "ANTHROPIC_CUSTOM_HEADERS": "x-team-id: 1\nx-task-id: t1",
        "ANTHROPIC_MODEL": "m1",
    }
    out = bili.rewrite_env(dict(env), proxy_origin="http://127.0.0.1:8787")
    assert out["ANTHROPIC_BASE_URL"] == (
        "http://127.0.0.1:8787/bili/http://127.0.0.1:8096/claude-code/default"
    )
    for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_CUSTOM_HEADERS", "ANTHROPIC_MODEL"):
        assert out[key] == env[key]

    # 已包过的不重复包（幂等）
    again = bili.rewrite_env(dict(out), proxy_origin="http://127.0.0.1:8787")
    assert again["ANTHROPIC_BASE_URL"] == out["ANTHROPIC_BASE_URL"]


@pytest.mark.parametrize(
    "upstream",
    [
        "http://127.0.0.1:8096/claude-code/default",
        "http://10.0.0.5:9000/v1",
        "https://api.example.com/v1",
        "http://localhost:8080/v1",
        "http://am.internal:8096/claude-code/default",
    ],
)
def test_bili_rewrite_env_multiple_upstreams(monkeypatch, upstream):
    _fresh_bili(monkeypatch)
    env = {"ANTHROPIC_BASE_URL": upstream, "ANTHROPIC_API_KEY": "k"}
    out = bili.rewrite_env(dict(env), proxy_origin="http://127.0.0.1:8787")
    assert out["ANTHROPIC_BASE_URL"] == f"http://127.0.0.1:8787/bili/{upstream}"
    assert out["ANTHROPIC_API_KEY"] == "k"


def test_bili_rewrite_env_disabled_is_noop(monkeypatch):
    _fresh_bili(monkeypatch)
    monkeypatch.setenv("VEGA_BILI_DISABLED", "1")
    env = {"ANTHROPIC_BASE_URL": "http://127.0.0.1:8096/claude-code/default"}
    out = bili.rewrite_env(dict(env), proxy_origin="http://127.0.0.1:8787")
    assert out["ANTHROPIC_BASE_URL"] == env["ANTHROPIC_BASE_URL"]


def test_bili_rewrite_env_unavailable_falls_back_direct(monkeypatch, caplog):
    _fresh_bili(monkeypatch)
    monkeypatch.setattr(bili, "health", lambda *a, **k: None)
    env = {"ANTHROPIC_BASE_URL": "http://127.0.0.1:8096/claude-code/default"}
    with caplog.at_level("WARNING", logger="vega.bili"):
        out = bili.rewrite_env(dict(env))
        again = bili.rewrite_env(dict(env))
    assert out["ANTHROPIC_BASE_URL"] == env["ANTHROPIC_BASE_URL"]
    assert again["ANTHROPIC_BASE_URL"] == env["ANTHROPIC_BASE_URL"]
    warnings = [r for r in caplog.records if "bili 代理不可用" in r.message]
    assert len(warnings) == 1


def test_bili_proxyable_rejects_cgnat_and_public_http():
    assert bili.proxyable("http://127.0.0.1:8096/x")
    assert bili.proxyable("http://[::1]:8096/x")
    assert bili.proxyable("http://192.168.1.10:8096/x")
    assert bili.proxyable("http://10.1.2.3/x")
    assert bili.proxyable("http://am.local:8096/x")
    assert bili.proxyable("https://api.example.com/v1")
    assert not bili.proxyable("http://100.64.0.1:8096/x")
    assert not bili.proxyable("http://[::ffff:100.64.0.1]:8096/x")
    assert not bili.proxyable("http://8.8.8.8:8080/x")
    assert not bili.proxyable("ftp://127.0.0.1/x")
    assert not bili.proxyable("not-a-url")


def test_bili_config_merges_providers_and_preserves_existing(monkeypatch, tmp_path):
    s = get_settings()
    monkeypatch.setenv(
        "VEGA_BILI_UPSTREAMS",
        " http://10.0.0.9:8000/ , http://am.internal:8096 ",
    )
    existing = {
        "theme": "keep",
        "providers": {
            s.am_base_url.rstrip("/"): {"passthrough": True, "models": {"m": {"compress": False}}},
            "http://custom.local:1": {"protocol": "openai"},
        },
    }
    cfg = bili.build_config(existing, p=9999)
    assert cfg["theme"] == "keep"
    assert cfg["autoUpdate"] is False and cfg["advisoryCheck"] is False
    assert cfg["host"] == "127.0.0.1" and cfg["port"] == 9999
    assert cfg["modelContextLimit"] == s.claude_max_context_tokens
    assert cfg["network"]["allowPrivateHttpProviders"] is True
    keys = {s.am_base_url.rstrip("/"), "http://10.0.0.9:8000", "http://am.internal:8096"}
    assert keys <= set(cfg["providers"])
    assert cfg["providers"]["http://custom.local:1"] == {"protocol": "openai"}
    am = cfg["providers"][s.am_base_url.rstrip("/")]
    assert am["protocol"] == "anthropic" and am["passthrough"] is True
    assert am["models"]["m"]["compress"] is False
    for name in (s.am_default_model, *s.claude_model_context_windows):
        assert am["models"][name]["context"] == context_window_for(name)
        assert am["models"][name]["output"] == s.claude_max_output_tokens

    path = tmp_path / "cfg" / "bili.json"
    assert bili._write_config(path, cfg) is True
    assert bili._write_config(path, cfg) is False
    assert json.loads(path.read_text(encoding="utf-8")) == cfg


def test_bili_start_fail_safe_without_binary(monkeypatch, tmp_path, caplog):
    _fresh_bili(monkeypatch)
    monkeypatch.setenv("VEGA_BILI_HOME", str(tmp_path / "bili-home"))
    monkeypatch.setattr(bili, "health", lambda *a, **k: None)
    monkeypatch.setattr(bili.shutil, "which", lambda _name, path=None: None)
    with caplog.at_level("WARNING", logger="vega.bili"):
        assert bili.start(tmp_path / "cfg") is None
    assert (tmp_path / "bili-home" / "config" / "billion-context.json").is_file()
    assert any("未找到 bili" in r.message for r in caplog.records)


def test_bili_start_disabled_skips(monkeypatch, tmp_path):
    _fresh_bili(monkeypatch)
    monkeypatch.setenv("VEGA_BILI_DISABLED", "1")
    monkeypatch.setenv("VEGA_BILI_HOME", str(tmp_path / "bili-home"))
    assert bili.start(tmp_path / "cfg") is None
    assert not (tmp_path / "bili-home").exists()


# ---------- RTK hook 包装脚本与 settings 同步 ----------


def test_rtk_wrapper_only_active_for_dev(monkeypatch, tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    rtk = bin_dir / "rtk"
    rtk.write_text("#!/bin/sh\necho \"rtk:$*\"\n", encoding="utf-8")
    rtk.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ.get('PATH', '')}")
    script = Path(__file__).resolve().parents[1] / "runner-rtk-hook.sh"
    import subprocess

    def run(active: str | None, disabled: str | None = None) -> str:
        env = {k: v for k, v in os.environ.items() if not k.startswith("VEGA_RTK_")}
        if active is not None:
            env["VEGA_RTK_ACTIVE"] = active
        if disabled is not None:
            env["VEGA_RTK_DISABLED"] = disabled
        p = subprocess.run(["sh", str(script)], input="{}", capture_output=True, text=True, env=env)
        assert p.returncode == 0
        return p.stdout

    assert run("1") == "rtk:hook claude\n"
    assert run(None) == ""
    assert run("0") == ""
    assert run("1", "1") == ""
    assert run("1", "true") == ""


def _settings_report() -> dict[str, list[str]]:
    return {"installed": [], "updated": [], "skipped": [], "failed": []}


def test_sync_rtk_hook_idempotent_preserves_settings_and_upgrades(monkeypatch, tmp_path):
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    monkeypatch.setenv("VEGA_CLAUDE_CONFIG_DIR", str(cfg))
    old_src = tmp_path / "old" / "runner-rtk-hook"
    new_src = tmp_path / "new" / "runner-rtk-hook"
    for p in (old_src, new_src):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("#!/bin/sh\n", encoding="utf-8")
    settings = {
        "theme": "dark",
        "enabledPlugins": {"context-mode@vega-plugins": True},
        "hooks": {
            "PreToolUse": [
                {"matcher": "Bash", "hooks": [{"type": "command", "command": old_src.as_posix()}]},
                {"matcher": "Read", "hooks": [{"type": "command", "command": "/usr/bin/other"}]},
            ],
            "Stop": [{"hooks": [{"type": "command", "command": "/usr/bin/stop"}]}],
        },
    }
    settings_path = cfg / "settings.json"
    settings_path.write_text(json.dumps(settings), encoding="utf-8")

    report = _settings_report()
    runner_mod._sync_rtk_hook(report, src=new_src)
    assert report["updated"] == ["rtk-hook"]
    got = json.loads(settings_path.read_text(encoding="utf-8"))
    assert got["theme"] == "dark"
    assert got["enabledPlugins"] == {"context-mode@vega-plugins": True}
    assert got["hooks"]["Stop"] == settings["hooks"]["Stop"]
    pre = got["hooks"]["PreToolUse"]
    assert len(pre) == 2
    assert pre[0]["matcher"] == "Read"
    assert pre[1] == {"matcher": "Bash", "hooks": [{"type": "command", "command": new_src.as_posix()}]}

    mtime = settings_path.stat().st_mtime_ns
    report = _settings_report()
    runner_mod._sync_rtk_hook(report, src=new_src)
    assert report["skipped"] == ["rtk-hook"]
    assert settings_path.stat().st_mtime_ns == mtime

    # 关闭开关：只移除自己的 hook，其他 hook 与字段保留
    monkeypatch.setenv("VEGA_RTK_DISABLED", "1")
    report = _settings_report()
    runner_mod._sync_rtk_hook(report, src=new_src)
    assert report["updated"] == ["rtk-hook"]
    got = json.loads(settings_path.read_text(encoding="utf-8"))
    assert len(got["hooks"]["PreToolUse"]) == 1
    assert got["hooks"]["PreToolUse"][0]["matcher"] == "Read"
    report = _settings_report()
    runner_mod._sync_rtk_hook(report, src=new_src)
    assert report["skipped"] == ["rtk-hook"]


def test_sync_rtk_hook_no_source_or_bad_json_is_safe(monkeypatch, tmp_path):
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    monkeypatch.setenv("VEGA_CLAUDE_CONFIG_DIR", str(cfg))
    report = _settings_report()
    runner_mod._sync_rtk_hook(report, src=tmp_path / "missing")
    assert report == _settings_report()
    assert not (cfg / "settings.json").exists()

    (cfg / "settings.json").write_text("{bad", encoding="utf-8")
    src = tmp_path / "runner-rtk-hook"
    src.write_text("#!/bin/sh\n", encoding="utf-8")
    report = _settings_report()
    runner_mod._sync_rtk_hook(report, src=src)
    assert report["failed"] == ["rtk-hook"]
    assert (cfg / "settings.json").read_text(encoding="utf-8") == "{bad"


# ---------- context-mode 插件同步 / 开关 ----------


def _fake_installed(cfg: Path, tmp_path: Path) -> Path:
    install = tmp_path / "cache" / "vega-plugins" / "context-mode" / "2.2.25"
    install.mkdir(parents=True, exist_ok=True)
    (install / "server.mjs").write_text("// server\n", encoding="utf-8")
    (cfg / "plugins").mkdir(parents=True, exist_ok=True)
    (cfg / "plugins" / "installed_plugins.json").write_text(
        json.dumps(
            {"version": 2, "plugins": {"context-mode@vega-plugins": [{"installPath": str(install)}]}}
        ),
        encoding="utf-8",
    )
    return install


def test_sync_context_mode_disabled_flips_enabled_flag(monkeypatch, tmp_path):
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    _fake_installed(cfg, tmp_path)
    settings_path = cfg / "settings.json"
    settings_path.write_text(
        json.dumps(
            {"theme": "dark", "enabledPlugins": {"context-mode@vega-plugins": True, "other@x": True}}
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("VEGA_CLAUDE_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("VEGA_CONTEXT_MODE_DISABLED", "1")
    report = _settings_report()
    runner_mod._sync_context_mode_plugin(report)
    assert report["updated"] == ["context-mode-plugin"]
    got = json.loads(settings_path.read_text(encoding="utf-8"))
    assert got["theme"] == "dark"
    assert got["enabledPlugins"]["context-mode@vega-plugins"] is False
    assert got["enabledPlugins"]["other@x"] is True
    report = _settings_report()
    runner_mod._sync_context_mode_plugin(report)
    assert report["skipped"] == ["context-mode-plugin"]


def test_sync_context_mode_installs_missing_plugin_from_bundled_source(monkeypatch, tmp_path):
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    monkeypatch.setenv("VEGA_CLAUDE_CONFIG_DIR", str(cfg))
    monkeypatch.delenv("VEGA_CONTEXT_MODE_DISABLED", raising=False)
    source = tmp_path / "plugins-src"
    (source / ".claude-plugin").mkdir(parents=True)
    (source / ".claude-plugin" / "marketplace.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("VEGA_CLAUDE_PLUGINS_DIR", str(source))
    calls: list[list[str]] = []

    def fake_run(cmd, **kw):
        calls.append(list(cmd))
        joined = " ".join(cmd)
        if joined == "claude plugin marketplace list":
            return _R(out="")
        if "marketplace add" in joined:
            return _R()
        if joined == "claude plugin install context-mode@vega-plugins":
            _fake_installed(cfg, tmp_path)
            return _R()
        return _R()

    monkeypatch.setattr(runner_mod.subprocess, "run", fake_run)
    report = _settings_report()
    runner_mod._sync_context_mode_plugin(report)
    assert report["installed"] == ["context-mode-plugin"]
    assert ["claude", "plugin", "marketplace", "add", str(source)] in calls
    assert ["claude", "plugin", "install", "context-mode@vega-plugins"] in calls
    got = json.loads((cfg / "settings.json").read_text(encoding="utf-8"))
    assert got["enabledPlugins"]["context-mode@vega-plugins"] is True

    calls.clear()
    report = _settings_report()
    runner_mod._sync_context_mode_plugin(report)
    assert report["skipped"] == ["context-mode-plugin"]
    assert calls == []


def test_sync_context_mode_no_source_noop(monkeypatch, tmp_path):
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    monkeypatch.setenv("VEGA_CLAUDE_CONFIG_DIR", str(cfg))
    monkeypatch.delenv("VEGA_CONTEXT_MODE_DISABLED", raising=False)
    monkeypatch.setenv("VEGA_CLAUDE_PLUGINS_DIR", str(tmp_path / "missing"))

    def fail_run(*a, **k):
        raise AssertionError("不应调用 claude CLI")

    monkeypatch.setattr(runner_mod.subprocess, "run", fail_run)
    report = _settings_report()
    runner_mod._sync_context_mode_plugin(report)
    assert report == _settings_report()


# ---------- context-mode 只读白名单 / 严格 MCP / 提示词 ----------


def test_readonly_args_only_allow_safe_context_mode_tools(monkeypatch, tmp_path):
    monkeypatch.delenv("VEGA_CONTEXT_MODE_DISABLED", raising=False)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    calls = [
        claude.plan_args("sid", False),
        claude.egm_plan_args("sid", False, str(tmp_path / "art")),
        claude.egm_review_args("sid", str(tmp_path / "art")),
        claude.light_review_args("sid", str(tmp_path / "art")),
    ]
    for args in calls:
        tools = args[args.index("--allowedTools") + 1].split(",")
        assert "mcp__context-mode__ctx_search" in tools
        assert "mcp__context-mode__ctx_stats" in tools
        assert "mcp__plugin_context-mode_context-mode__ctx_search" in tools
        assert "mcp__plugin_context-mode_context-mode__ctx_stats" in tools
        for bad in (
            "ctx_execute",
            "ctx_batch",
            "ctx_index",
            "ctx_resume",
            "ctx_purge",
            "ctx_upgrade",
            "ctx_doctor",
        ):
            assert not any(t.endswith(bad) for t in tools), (bad, tools)
        prompt = args[args.index("--append-system-prompt") + 1]
        assert "ctx_search" in prompt and "ctx_execute" in prompt
        assert "Bash(rtk" not in tools and "rtk" not in tools

    # 关闭开关：ctx 工具与提示词都消失
    monkeypatch.setenv("VEGA_CONTEXT_MODE_DISABLED", "1")
    args = claude.plan_args("sid", False)
    tools = args[args.index("--allowedTools") + 1]
    assert "ctx_search" not in tools
    assert "ctx_search" not in args[args.index("--append-system-prompt") + 1]


async def test_run_claude_sets_rtk_only_for_dev_and_wraps_with_bili(monkeypatch, tmp_path):
    from vega.claude import run_claude

    _fresh_bili(monkeypatch)
    monkeypatch.setattr(bili, "health", lambda *a, **k: {"ok": True})
    monkeypatch.setenv("VEGA_BILI_PORT", "8787")
    monkeypatch.setenv("VEGA_RTK_ACTIVE", "1")  # 宿主继承值也必须被清掉

    stub = tmp_path / "claude-env-stub"
    stub.write_text(
        f"#!{sys.executable}\n"
        "import json, os\n"
        "payload = {k: os.environ.get(k) for k in "
        "('VEGA_RTK_ACTIVE', 'ANTHROPIC_BASE_URL', 'ANTHROPIC_API_KEY')}\n"
        "print(json.dumps({'type': 'result', 'result': json.dumps(payload), 'is_error': False}), flush=True)\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    monkeypatch.setattr(get_settings(), "claude_bin", str(stub))
    base = "http://127.0.0.1:8096/claude-code/default"
    env_extra = {"ANTHROPIC_BASE_URL": base, "ANTHROPIC_API_KEY": "sk-test"}

    evts = [e async for e in run_claude(claude.dev_args("sid"), env_extra, prompt="hi")]
    result = json.loads(evts[-2]["text"] if evts[-1]["kind"] == "timing" else evts[-1]["text"])
    assert result["VEGA_RTK_ACTIVE"] == "1"
    assert result["ANTHROPIC_BASE_URL"] == f"http://127.0.0.1:8787/bili/{base}"
    assert result["ANTHROPIC_API_KEY"] == "sk-test"
    # 原 dict 不被就地改写
    assert env_extra["ANTHROPIC_BASE_URL"] == base

    evts = [e async for e in run_claude(claude.plan_args("sid", False), env_extra, prompt="hi")]
    result_evt = next(e for e in evts if e["kind"] == "result")
    result = json.loads(result_evt["text"])
    assert result["VEGA_RTK_ACTIVE"] is None
    assert result["ANTHROPIC_BASE_URL"] == f"http://127.0.0.1:8787/bili/{base}"

# ---------- 只读阶段 PreToolUse hook（runner-readonly-hook）settings 同步 ----------


def test_sync_readonly_hook_idempotent_preserves_rtk_and_upgrades(monkeypatch, tmp_path):
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    monkeypatch.setenv("VEGA_CLAUDE_CONFIG_DIR", str(cfg))
    monkeypatch.delenv("VEGA_RTK_DISABLED", raising=False)
    monkeypatch.delenv("VEGA_READONLY_HOOK_DISABLED", raising=False)
    rtk_src = tmp_path / "rtk" / "runner-rtk-hook"
    ro_old = tmp_path / "old" / "runner-readonly-hook"
    ro_new = tmp_path / "new" / "runner-readonly-hook"
    for p in (rtk_src, ro_old, ro_new):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("#!/bin/sh\n", encoding="utf-8")
    settings = {
        "theme": "dark",
        "hooks": {
            "PreToolUse": [
                {"matcher": "Bash", "hooks": [{"type": "command", "command": ro_old.as_posix()}]},
                {"matcher": "Read", "hooks": [{"type": "command", "command": "/usr/bin/other"}]},
            ],
        },
    }
    settings_path = cfg / "settings.json"
    settings_path.write_text(json.dumps(settings), encoding="utf-8")

    report = _settings_report()
    runner_mod._sync_rtk_hook(report, src=rtk_src)
    runner_mod._sync_readonly_hook(report, src=ro_new)
    assert report["installed"] == ["rtk-hook"]
    assert report["updated"] == ["readonly-hook"]
    got = json.loads(settings_path.read_text(encoding="utf-8"))
    pre = got["hooks"]["PreToolUse"]
    assert len(pre) == 3
    assert pre[0]["matcher"] == "Read"
    commands = [e["hooks"][0]["command"] for e in pre[1:]]
    assert commands == [rtk_src.as_posix(), ro_new.as_posix()]

    # 再同步一次：两个 hook 都 skipped，settings.json mtime 不变
    mtime = settings_path.stat().st_mtime_ns
    report = _settings_report()
    runner_mod._sync_rtk_hook(report, src=rtk_src)
    runner_mod._sync_readonly_hook(report, src=ro_new)
    assert report["skipped"] == ["rtk-hook", "readonly-hook"]
    assert settings_path.stat().st_mtime_ns == mtime

    # 只关闭只读 hook：仅移除 read-only 条目，RTK 与其它 hook 保留
    monkeypatch.setenv("VEGA_READONLY_HOOK_DISABLED", "1")
    report = _settings_report()
    runner_mod._sync_readonly_hook(report, src=ro_new)
    assert report["updated"] == ["readonly-hook"]
    got = json.loads(settings_path.read_text(encoding="utf-8"))
    cmds = [
        h["command"]
        for e in got["hooks"]["PreToolUse"]
        for h in e["hooks"]
    ]
    assert rtk_src.as_posix() in cmds
    assert ro_new.as_posix() not in cmds
    assert "/usr/bin/other" in cmds


def test_sync_readonly_hook_handles_script_name_and_missing_source(monkeypatch, tmp_path):
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    monkeypatch.setenv("VEGA_CLAUDE_CONFIG_DIR", str(cfg))
    monkeypatch.delenv("VEGA_READONLY_HOOK_DISABLED", raising=False)
    report = _settings_report()
    runner_mod._sync_readonly_hook(report, src=tmp_path / "missing")
    assert report == _settings_report()
    assert not (cfg / "settings.json").exists()

    # 旧条目名 runner-readonly-hook.sh / runner-readonly-hook 都算我们自己的
    script = tmp_path / "runner-readonly-hook.sh"
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    (cfg / "settings.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Bash",
                            "hooks": [
                                {"type": "command", "command": "/opt/runner-readonly-hook"},
                                {"type": "command", "command": str(script)},
                            ],
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    report = _settings_report()
    runner_mod._sync_readonly_hook(report, src=script)
    assert report["updated"] == ["readonly-hook"]
    got = json.loads((cfg / "settings.json").read_text(encoding="utf-8"))
    pre = got["hooks"]["PreToolUse"]
    assert pre == [{"matcher": "Bash", "hooks": [{"type": "command", "command": str(script)}]}]

    (cfg / "settings.json").write_text("{bad", encoding="utf-8")
    report = _settings_report()
    runner_mod._sync_readonly_hook(report, src=script)
    assert report["failed"] == ["readonly-hook"]
    assert (cfg / "settings.json").read_text(encoding="utf-8") == "{bad"
