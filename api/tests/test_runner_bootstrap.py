"""bootstrap 子命令：幂等探测（全命中零安装）/ 新机安装清单序列 / .claude.json 深合并。"""

from __future__ import annotations

import json

import pytest

from vega import runner as runner_mod
from vega.runner import bootstrap


class _R:  # subprocess.run 的假返回值
    def __init__(self, rc: int = 0, out: str = "") -> None:
        self.returncode = rc
        self.stdout = out
        self.stderr = ""


def test_bootstrap_all_present_zero_installs(monkeypatch, tmp_path):
    monkeypatch.setenv("VEGA_CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(runner_mod.shutil, "which", lambda name, path=None: f"/fake/bin/{name}")
    calls: list[list[str]] = []

    def fake_run(cmd, **kw):
        calls.append(list(cmd))
        joined = " ".join(cmd)
        if joined == "crg-daemon status":
            return _R(out="Daemon:  running (PID 1)")
        if joined == "claude plugin marketplace list":
            return _R(out="claude-plugins-official")
        if joined == "claude plugin list":
            return _R(
                out="typescript-lsp@claude-plugins-official\n"
                "pyright-lsp@claude-plugins-official\njdtls-lsp@claude-plugins-official"
            )
        return _R()

    monkeypatch.setattr(runner_mod.subprocess, "run", fake_run)
    report = bootstrap()

    assert report["failed"] == []
    assert report["installed"] == []
    assert set(report["skipped"]) == {
        "node", "jq", "ast-grep", "uv", "code-review-graph", "serena", "jdtls",
        "typescript-language-server", "pyright", "claude-cli", "crg-daemon",
        "plugin-marketplace", "typescript-lsp", "pyright-lsp", "jdtls-lsp",
    }
    # 全命中时不发任何安装/拉起命令
    assert not any("install" in " ".join(c) or "marketplace add" in " ".join(c) for c in calls)
    assert not any(c[:2] == ["crg-daemon", "start"] for c in calls)


def test_bootstrap_skips_github_marketplace_when_image_plugins_present(monkeypatch, tmp_path):
    """镜像已从本地 vega-plugins 装好插件时，不再拉 GitHub 市场（否则同插件两份）。"""
    monkeypatch.setenv("VEGA_CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(runner_mod.shutil, "which", lambda name, path=None: f"/fake/bin/{name}")
    calls: list[list[str]] = []

    def fake_run(cmd, **kw):
        calls.append(list(cmd))
        joined = " ".join(cmd)
        if joined == "crg-daemon status":
            return _R(out="Daemon: running (PID 1)")
        if joined == "claude plugin marketplace list":
            return _R(out="vega-plugins")
        if joined == "claude plugin list":
            return _R(
                out="typescript-lsp@vega-plugins\n"
                "pyright-lsp@vega-plugins\njdtls-lsp@vega-plugins"
            )
        return _R()

    monkeypatch.setattr(runner_mod.subprocess, "run", fake_run)
    report = bootstrap()

    assert not any("marketplace add" in " ".join(c) for c in calls)
    assert {"plugin-marketplace", "typescript-lsp", "pyright-lsp", "jdtls-lsp"} <= set(report["skipped"])


def test_bootstrap_fresh_machine_install_sequence(monkeypatch, tmp_path):
    monkeypatch.setenv("VEGA_CLAUDE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setattr(runner_mod.shutil, "which", lambda name, path=None: f"/fake/bin/{name}" if name == "brew" else None)
    calls: list[list[str]] = []
    monkeypatch.setattr(runner_mod.subprocess, "run", lambda cmd, **kw: (calls.append(list(cmd)), _R())[1])
    report = bootstrap()

    flat = [" ".join(c) for c in calls]
    expected = [
        "brew install node",
        "brew install jq",
        "brew install ast-grep",
        "brew install uv",
        "uv tool install code-review-graph",
        "uv tool install serena-agent",
        "brew install jdtls",
        "npm install -g typescript typescript-language-server",
        "npm install -g pyright",
        "npm install -g @anthropic-ai/claude-code",
        "crg-daemon start",
        "claude plugin marketplace add anthropics/claude-plugins-official",
        "claude plugin install typescript-lsp@claude-plugins-official",
        "claude plugin install pyright-lsp@claude-plugins-official",
        "claude plugin install jdtls-lsp@claude-plugins-official",
    ]
    pos = [flat.index(c) for c in expected]
    assert pos == sorted(pos)  # 按清单顺序全部发出
    assert report["skipped"] == []
    assert report["installed"] == [
        "node", "jq", "ast-grep", "uv", "code-review-graph", "serena", "jdtls",
        "typescript-language-server", "pyright", "claude-cli", "crg-daemon",
        "plugin-marketplace", "typescript-lsp", "pyright-lsp", "jdtls-lsp",
    ]
    # MCP 条目落在 .claude.json（settings.json 的 mcpServers 运行时不生效）
    data = json.loads((tmp_path / "cfg" / ".claude.json").read_text(encoding="utf-8"))
    assert data["mcpServers"]["code-review-graph"]["command"] == "code-review-graph"
    assert data["mcpServers"]["code-review-graph"]["args"] == ["mcp"]
    assert "CRG_OPENAI_BASE_URL" in data["mcpServers"]["code-review-graph"]["env"]
    assert data["mcpServers"]["serena"]["command"] == "serena"


def test_bootstrap_settings_deep_merge(monkeypatch, tmp_path):
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    original = {
        "extraKnownMarketplaces": {"claude-plugins-official": {"source": {"source": "github", "repo": "x"}}},
        "other": 1,
        "mcpServers": {"keep": {"command": "x"}},
    }
    (cfg / ".claude.json").write_text(json.dumps(original, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("VEGA_CLAUDE_CONFIG_DIR", str(cfg))
    monkeypatch.setattr(runner_mod.shutil, "which", lambda name, path=None: f"/fake/bin/{name}")
    monkeypatch.setattr(runner_mod.subprocess, "run", lambda cmd, **kw: _R())
    bootstrap()

    data = json.loads((cfg / ".claude.json").read_text(encoding="utf-8"))
    assert data["other"] == 1  # 无关键保留
    assert data["extraKnownMarketplaces"] == original["extraKnownMarketplaces"]
    assert data["mcpServers"]["keep"] == {"command": "x"}  # 已有 MCP server 保留
    assert data["mcpServers"]["code-review-graph"]["args"] == ["mcp"]


def test_bootstrap_requires_brew(monkeypatch):
    monkeypatch.setattr(runner_mod.shutil, "which", lambda name, path=None: None)
    with pytest.raises(SystemExit):
        bootstrap()


def _skill_tree(root, name: str, body: str = "v1") -> None:
    d = root / name
    (d / "scripts").mkdir(parents=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\n---\n{body}\n", encoding="utf-8")
    (d / "scripts" / "run.py").write_text(f"print({name!r})\n", encoding="utf-8")


def test_sync_document_skills_install_skip_update_idempotent(monkeypatch, tmp_path):
    src = tmp_path / "opt-skills"
    for name in runner_mod.DOCUMENT_SKILLS:
        _skill_tree(src, name)
    monkeypatch.setenv("VEGA_CLAUDE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.delenv("VEGA_DOCUMENT_SKILLS_DIR", raising=False)

    def new_report():
        return {"installed": [], "updated": [], "skipped": [], "failed": []}

    # 空卷首次同步：4 个全装
    report = new_report()
    runner_mod._sync_document_skills(report, src=src)
    skills = tmp_path / "cfg" / "skills"
    assert report == {
        "installed": [f"skill-{n}" for n in runner_mod.DOCUMENT_SKILLS],
        "updated": [], "skipped": [], "failed": [],
    }
    assert (skills / "docx" / "scripts" / "run.py").read_text(encoding="utf-8") == "print('docx')\n"

    # 第二次：内容一致，全跳过
    report = new_report()
    runner_mod._sync_document_skills(report, src=src)
    assert report["skipped"] == [f"skill-{n}" for n in runner_mod.DOCUMENT_SKILLS]
    assert report["installed"] == report["updated"] == report["failed"] == []

    # 源更新 + 目标多出旧文件：覆盖为新内容，旧文件清掉
    (skills / "pptx" / "stale.txt").write_text("old", encoding="utf-8")
    (src / "pptx" / "SKILL.md").write_text("---\nname: pptx\n---\nv2\n", encoding="utf-8")
    report = new_report()
    runner_mod._sync_document_skills(report, src=src)
    assert report["updated"] == ["skill-pptx"]
    assert set(report["skipped"]) == {f"skill-{n}" for n in ("xlsx", "docx", "pdf")}
    assert "v2" in (skills / "pptx" / "SKILL.md").read_text(encoding="utf-8")
    assert not (skills / "pptx" / "stale.txt").exists()

    # 用户删掉一个目录：重新装回
    import shutil

    shutil.rmtree(skills / "pdf")
    report = new_report()
    runner_mod._sync_document_skills(report, src=src)
    assert report["installed"] == ["skill-pdf"]


def test_sync_document_skills_absent_source_is_noop(monkeypatch, tmp_path):
    monkeypatch.setenv("VEGA_CLAUDE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("VEGA_DOCUMENT_SKILLS_DIR", str(tmp_path / "missing"))
    report = {"installed": [], "updated": [], "skipped": [], "failed": []}
    runner_mod._sync_document_skills(report)
    assert report == {"installed": [], "updated": [], "skipped": [], "failed": []}


def test_sync_document_skills_preserves_unrelated_config(monkeypatch, tmp_path):
    src = tmp_path / "opt-skills"
    _skill_tree(src, "docx")
    cfg = tmp_path / "cfg"
    (cfg / "skills" / "my-skill").mkdir(parents=True)
    (cfg / "skills" / "my-skill" / "SKILL.md").write_text("keep", encoding="utf-8")
    (cfg / "plugins").mkdir()
    (cfg / "plugins" / "state.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("VEGA_CLAUDE_CONFIG_DIR", str(cfg))

    report = {"installed": [], "updated": [], "skipped": [], "failed": []}
    runner_mod._sync_document_skills(report, src=src)
    assert report["installed"] == ["skill-docx"]
    assert (cfg / "skills" / "my-skill" / "SKILL.md").read_text(encoding="utf-8") == "keep"
    assert (cfg / "plugins" / "state.json").read_text(encoding="utf-8") == "{}"


def test_sync_document_skills_records_failure_without_aborting(monkeypatch, tmp_path):
    src = tmp_path / "opt-skills"
    for name in ("xlsx", "docx"):
        _skill_tree(src, name)
    cfg = tmp_path / "cfg"
    monkeypatch.setenv("VEGA_CLAUDE_CONFIG_DIR", str(cfg))
    real_copytree = runner_mod.shutil.copytree

    def flaky_copytree(s, d, *a, **kw):
        if "xlsx" in str(s):
            raise OSError("disk full")
        return real_copytree(s, d, *a, **kw)

    monkeypatch.setattr(runner_mod.shutil, "copytree", flaky_copytree)
    report = {"installed": [], "updated": [], "skipped": [], "failed": []}
    runner_mod._sync_document_skills(report, src=src)
    assert report["failed"] == ["skill-xlsx"]
    assert report["installed"] == ["skill-docx"]
    assert (cfg / "skills" / "docx" / "SKILL.md").exists()


def test_bootstrap_calls_document_skill_sync(monkeypatch, tmp_path):
    src = tmp_path / "opt-skills"
    _skill_tree(src, "docx")
    cfg = tmp_path / "cfg"
    monkeypatch.setenv("VEGA_CLAUDE_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("VEGA_DOCUMENT_SKILLS_DIR", str(src))
    monkeypatch.setattr(runner_mod.shutil, "which", lambda name, path=None: f"/fake/bin/{name}")

    def fake_run(cmd, **kw):
        joined = " ".join(cmd)
        if joined == "crg-daemon status":
            return _R(out="Daemon: running (PID 1)")
        if joined == "claude plugin list":
            return _R(
                out="typescript-lsp@vega-plugins\n"
                "pyright-lsp@vega-plugins\njdtls-lsp@vega-plugins"
            )
        return _R()

    monkeypatch.setattr(runner_mod.subprocess, "run", fake_run)
    report = bootstrap()
    assert report["installed"] == ["skill-docx"]
    assert report["updated"] == []
    assert (cfg / "skills" / "docx" / "SKILL.md").exists()
