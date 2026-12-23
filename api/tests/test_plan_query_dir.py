"""只读问答：跑在各仓 base_ref 对应的基线（缺失回落默认分支）、仓库不可达退到需求文档目录、
工具白名单不再整体放行 Bash。"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

from sqlalchemy import select

from vega import runner as runner_mod
from vega.claude import plan_args
from vega.config import get_settings
from vega.crypto import decrypt
from vega.models import Requirement, RunnerTask
from vega.runner import Runner


def _rev(cwd: Path, ref: str) -> str:
    return subprocess.run(["git", "rev-parse", ref], cwd=str(cwd), capture_output=True, text=True).stdout.strip()


def _bare_rev(bare: Path, ref: str) -> str:
    return subprocess.run(
        ["git", "--git-dir", str(bare), "rev-parse", ref], capture_output=True, text=True
    ).stdout.strip()


def _seed_bare(root: Path) -> tuple[Path, str]:
    """裸仓的 HEAD 故意停在 feature/x：默认分支 master 只能靠 fetch 补出来。

    另有 tag v1.0 指向独立的 tag 提交（内容与 master / feature/x 都不同）。
    """
    seed = root / "seed"
    seed.mkdir(parents=True)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q", "-b", "master", str(seed)], check=True)
    (seed / "README.md").write_text("# repo\n", encoding="utf-8")
    subprocess.run([*git, "add", "-A"], cwd=seed, check=True)
    subprocess.run([*git, "commit", "-qm", "init"], cwd=seed, check=True)
    master = _rev(seed, "HEAD")
    subprocess.run(["git", "checkout", "-qb", "feature/x"], cwd=seed, check=True)
    (seed / "README.md").write_text("# repo\nfeature\n", encoding="utf-8")
    subprocess.run([*git, "commit", "-qam", "feat"], cwd=seed, check=True)
    feature = _rev(seed, "HEAD")
    (seed / "README.md").write_text("# repo\ntag\n", encoding="utf-8")
    subprocess.run([*git, "commit", "-qam", "tag"], cwd=seed, check=True)
    subprocess.run(["git", "tag", "v1.0"], cwd=seed, check=True)
    subprocess.run(["git", "reset", "-q", "--hard", feature], cwd=seed, check=True)
    bare = root / "repo.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(bare)], check=True)
    return bare, master


def _repo_entry(
    name: str,
    path: str,
    url: str,
    *,
    role: str = "primary",
    base_ref: str | None = None,
    default_branch: str = "master",
) -> dict:
    item = {
        "system_id": 1,
        "name": name,
        "path": path,
        "role": role,
        "git_http_url": url,
        "default_branch": default_branch,
    }
    if base_ref is not None:
        item["base_ref"] = base_ref
    return item


def _payload(req_id: int, url: str | None = None) -> dict:
    p = {
        "requirement_id": req_id,
        "session_id": "sid",
        "resume": False,
        "prompt": "入口在哪",
        "mode": "requirement",
        "docs": [],
        "claude_env": {},
    }
    if url:
        p["git_http_url"] = url
        p["git_token"] = ""
        p["default_branch"] = "master"
    return p


async def _run_turn(monkeypatch, runner: Runner, payload: dict) -> dict:
    seen: dict = {}

    async def fake_run_claude(args, env, *, cwd=None, prompt=None, partial=False):
        seen["args"] = args
        seen["cwd"] = cwd
        seen["prompt"] = prompt
        yield {"kind": "result", "text": "答"}

    async def noop_emit(*_a, **_k):
        return None

    async def fake_result(task_id, status, error=None, data=None):
        seen["result"] = (status, error, data)

    monkeypatch.setattr(runner_mod, "run_claude", fake_run_claude)
    monkeypatch.setattr(runner, "_emit", noop_emit)
    monkeypatch.setattr(runner, "_result", fake_result)
    await runner._exec_plan_turn(1, payload)
    return seen


def test_plan_args_have_no_bare_bash():
    args = plan_args("sid", False)
    tools = args[args.index("--allowedTools") + 1].split(",")
    assert "Bash" not in tools
    assert {"Read", "Grep", "Glob", "LS", "Skill"} <= set(tools)
    # AM proxy 注入的 <knowledge_tools>/<skill_tools> 都要求用 Bash curl，不放行会每轮被审批拒
    assert any("memory-bridge" in t for t in tools)
    assert any("skill-bridge" in t for t in tools)
    assert f"Bash(curl *{get_settings().am_knowledge_base_url}/v3/tools/*)" in tools
    # 需求文档走 document skills 只读解析：统一经 office_read 固定子命令（参数收窄、只到 stdout），
    # 不再放行能追加 -o 的裸 pandoc/markitdown/pdftotext 前缀
    for t in (
        "Bash(python -m vega.office_read *)",
        "Bash(python3 -m vega.office_read *)",
    ):
        assert t in tools
    assert not any(
        k in t
        for t in tools
        for k in ("pandoc", "markitdown", "pdftotext", "qpdf", "slide_text", "soffice", "python -c")
    )


def test_plan_args_extra_dirs_are_read_only():
    """文档/附件目录在 cwd 之外：--add-dir 放行读取，但不给 Write/Edit/Bash。"""
    dirs = ["/w/vega-runner/docs/req-1", "/w/vega-runner/attachments/req-1"]
    args = plan_args("sid", False, extra_dirs=dirs)
    assert [args[i + 1] for i, a in enumerate(args) if a == "--add-dir"] == dirs
    tools = args[args.index("--allowedTools") + 1].split(",")
    assert "Bash" not in tools and "Write" not in tools and "Edit" not in tools
    assert "--add-dir" not in plan_args("sid", False)


def test_plan_args_allow_crg_read_tools_and_no_max_turns():
    """方案讨论要能查现有实现：放行 CRG 只读工具，同时不给建图/写工具，且不设轮次上限。"""
    args = plan_args("sid", False)
    tools = args[args.index("--allowedTools") + 1].split(",")
    assert "LSP" in tools
    assert "Bash(git log *)" in tools
    # 多仓时关联仓只能 git -C；只放行只读子命令
    assert "Bash(git -C * log *)" in tools
    assert not any(t.startswith("Bash(git grep") for t in tools)
    assert "mcp__code-review-graph__get_minimal_context_tool" in tools
    assert "mcp__code-review-graph__semantic_search_nodes_tool" in tools
    assert "mcp__code-review-graph__build_or_update_graph_tool" not in tools
    assert args[args.index("--setting-sources") + 1] == "user"
    assert "--max-turns" not in args


def test_plan_args_permission_mode_opt_in():
    """默认不带 --permission-mode（plan 模式会把寒暄当任务）；plan 也不透传。"""
    assert "--permission-mode" not in plan_args("sid", False)
    assert "--permission-mode" not in plan_args("sid", False, permission_mode="default")
    # CLI 2.1.3xx 无头 plan 的 auto 审批认不出自定义模型名，整轮工具被拦
    assert "--permission-mode" not in plan_args("sid", False, permission_mode="plan")
    args = plan_args("sid", False, permission_mode="acceptEdits")
    assert args[args.index("--permission-mode") + 1] == "acceptEdits"


def test_plan_args_plan_mode_is_platform_prompt():
    """plan 的语义由平台侧追加系统提示实现：先调研再出方案，白名单仍是只读。"""
    from vega.claude import _DIALOG_TOOLS_PROMPT, _PLAN_MODE_PROMPT

    args = plan_args("sid", False, permission_mode="plan")
    prompt = args[args.index("--append-system-prompt") + 1]
    assert _PLAN_MODE_PROMPT in prompt and _DIALOG_TOOLS_PROMPT in prompt
    # 提示里明确寒暄直接答，避免「你好」也被当成仓库调研任务
    assert "寒暄" in _PLAN_MODE_PROMPT and "## 计划" in _PLAN_MODE_PROMPT
    tools = args[args.index("--allowedTools") + 1].split(",")
    assert "Bash" not in tools and "Write" not in tools and "Edit" not in tools
    assert "Skill" in tools and "Bash(python -m vega.office_read *)" in tools
    assert "office_read" in _DIALOG_TOOLS_PROMPT and "document skill" in _DIALOG_TOOLS_PROMPT
    # 默认/其他模式也带工具边界提示：模型不能拿 Bash 探索仓库，否则会被权限审批拦下
    for perm in (None, "default", "acceptEdits"):
        got = plan_args("sid", False, permission_mode=perm)
        assert got[got.index("--append-system-prompt") + 1].startswith(_DIALOG_TOOLS_PROMPT)

    # 默认与计划模式都必须点名 CRG 图谱/向量工具，并说明多仓 repo_root 与降级约束
    for perm in (None, "default", "plan"):
        got = plan_args("sid", False, permission_mode=perm)
        prompt = got[got.index("--append-system-prompt") + 1]
        for name in (
            "mcp__code-review-graph__semantic_search_nodes_tool",
            "mcp__code-review-graph__query_graph_tool",
            "mcp__code-review-graph__get_impact_radius_tool",
        ):
            assert name in prompt
        assert "repo_root" in prompt and "降级" in prompt and "Grep" in prompt


def test_plan_args_strict_mcp_only_crg(tmp_path, monkeypatch):
    """每轮只加载 CRG + context-mode 两个 MCP（省 serena 冷启动），CRG 定义来自 .claude.json。"""
    crg = {"command": "code-review-graph", "args": ["mcp"], "env": {"CRG_OPENAI_MODEL": "m"}}
    (tmp_path / ".claude.json").write_text(
        json.dumps({"mcpServers": {"code-review-graph": crg, "serena": {"command": "serena"}}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("VEGA_CONTEXT_MODE_SERVER", "/opt/cm/server.mjs")
    cm = {"type": "stdio", "command": "node", "args": ["/opt/cm/server.mjs", "--agent", "claude-code"]}
    args = plan_args("sid", False)
    assert "--strict-mcp-config" in args
    # 单 token 形式：可变长的 --mcp-config 用空格形式会吃掉后面的 prompt
    cfg = next(a for a in args if a.startswith("--mcp-config="))
    assert json.loads(cfg.split("=", 1)[1]) == {
        "mcpServers": {"code-review-graph": crg, "context-mode": cm}
    }
    assert "--mcp-config" not in args

    # 常驻 HTTP server 的 URL 优先于 .claude.json 里的 stdio 定义（同一份工具表）
    url = "http://127.0.0.1:34567/mcp"
    args = plan_args("sid", False, crg_url=url)
    cfg = next(a for a in args if a.startswith("--mcp-config="))
    assert json.loads(cfg.split("=", 1)[1]) == {
        "mcpServers": {
            "code-review-graph": {"type": "http", "url": url},
            "context-mode": cm,
        }
    }

    # 关闭 context-mode 开关：严格配置只剩 CRG，白名单与提示词也不含 ctx 工具
    monkeypatch.setenv("VEGA_CONTEXT_MODE_DISABLED", "1")
    args = plan_args("sid", False, crg_url=url)
    cfg = next(a for a in args if a.startswith("--mcp-config="))
    assert json.loads(cfg.split("=", 1)[1]) == {
        "mcpServers": {"code-review-graph": {"type": "http", "url": url}}
    }
    assert "ctx_search" not in args[args.index("--allowedTools") + 1]
    monkeypatch.delenv("VEGA_CONTEXT_MODE_DISABLED")

    # 关掉开关 / 读不到定义（自定义 CLAUDE_CONFIG_DIR 没这文件）时退回 CLI 默认加载
    monkeypatch.setattr(get_settings(), "plan_strict_mcp", False)
    assert "--strict-mcp-config" not in plan_args("sid", False)
    monkeypatch.setattr(get_settings(), "plan_strict_mcp", True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "empty"))
    assert "--strict-mcp-config" not in plan_args("sid", False)


async def test_plan_turn_logs_timing(tmp_path, monkeypatch, caplog):
    """一轮的耗时拆解落一行 plan_timing（排队/准备/冷启动/首字/生成），不进直播。"""
    import logging

    caplog.set_level(logging.INFO, logger="vega.runner")
    runner = Runner(workdir=tmp_path / "home")
    seen: dict = {"kinds": []}

    async def fake_run_claude(args, env, *, cwd=None, prompt=None, partial=False):
        yield {"kind": "timing", "timing": {"boot": 1.5, "ttft": 2.5, "total": 4.0}}
        yield {"kind": "text", "text": "答"}
        yield {"kind": "result", "text": "答"}

    async def fake_emit(_task_id, evt):
        seen["kinds"].append(evt["kind"])

    async def fake_result(task_id, status, error=None, data=None):
        seen["result"] = (status, error, data)

    monkeypatch.setattr(runner_mod, "run_claude", fake_run_claude)
    monkeypatch.setattr(runner, "_emit", fake_emit)
    monkeypatch.setattr(runner, "_result", fake_result)

    payload = _payload(9100)  # 无仓库：落在需求文档目录，不碰 git
    payload["mode"] = "plan"
    payload["permission_mode"] = "plan"
    await runner._exec_plan_turn(1, payload, queue_wait=0.25)

    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("plan_timing"))
    data = json.loads(line.split(" ", 1)[1])
    assert data["queue_wait"] == 0.25 and data["perm"] == "plan" and data["req"] == 9100
    assert data["boot"] == 1.5 and data["total"] == 4.0 and data["prep"] >= 0
    assert data["mcp_transport"] == "stdio"  # 无仓库 → 没有常驻 server
    assert "timing" not in seen["kinds"]
    assert seen["result"][0] == "done"


async def test_plan_turn_counts_lock_wait_outside_prep(tmp_path, monkeypatch):
    """同需求锁等待单独记进 lock_wait：连发几轮时它是上一轮的时长，不能混进 prep。"""
    runner = Runner(workdir=tmp_path / "home")
    seen: dict = {}

    async def fake_exec(tid, payload, *, t_task=None, queue_wait=None, lock_wait=None):
        seen["lock_wait"] = lock_wait
        seen["t_task"] = t_task

    monkeypatch.setattr(runner, "_exec_plan_turn", fake_exec)

    held = runner._req_lock(9100)
    await held.acquire()
    run = asyncio.create_task(
        runner._run_task({"id": 1, "type": "plan_turn", "payload": {"requirement_id": 9100}})
    )
    await asyncio.sleep(0.2)
    assert seen == {}  # 还在等锁，没进 prep
    held.release()
    await run

    assert seen["lock_wait"] >= 0.15
    assert seen["t_task"] is not None


async def test_plan_crg_url_gates_on_repo_and_switch(tmp_path, monkeypatch):
    """只有「有主仓 + 开关打开」才去要常驻 server；否则 (None, off)（走 stdio）。"""
    runner = Runner(workdir=tmp_path / "home")
    calls: list[str] = []

    class FakePool:
        def url_if_ready(self, repo):
            calls.append(repo)
            return "http://127.0.0.1:34567/mcp", "ready"

    runner._crg_http = FakePool()
    monkeypatch.setattr(get_settings(), "plan_crg_http", True)

    assert await runner._plan_crg_url("/w/repo", None) == (None, "off")
    assert await runner._plan_crg_url(None, {"repo": "/w/repo"}) == (None, "off")
    assert calls == []
    assert await runner._plan_crg_url("/w/repo", {"repo": "/w/repo"}) == (
        "http://127.0.0.1:34567/mcp",
        "ready",
    )
    assert calls == ["/w/repo"]

    monkeypatch.setattr(get_settings(), "plan_crg_http", False)
    assert await runner._plan_crg_url("/w/repo", {"repo": "/w/repo"}) == (None, "off")
    assert calls == ["/w/repo"]


async def test_repo_fetch_ttl_skips_resync(tmp_path, monkeypatch):
    """TTL 内复用常驻仓：连续追问不必每轮 fetch+checkout（默认 0 = 语义不变）。"""
    bare, _master = _seed_bare(tmp_path)
    url = f"file://{bare}"
    syncs = {"n": 0}

    def bump(_self, _repo):
        syncs["n"] += 1

    monkeypatch.setattr(Runner, "_crg_sync_bg", bump)
    monkeypatch.setattr(Runner, "_daemon_register", lambda _self, _repo: None)
    runner = Runner(workdir=tmp_path / "home")
    payload = _payload(9200, url)

    first = await runner._ensure_project_repo(payload)
    assert syncs["n"] == 1
    assert await runner._ensure_project_repo(payload, max_age=60) == first
    assert syncs["n"] == 1  # TTL 内直接复用
    # 用「一小时前」而不是 0：monotonic 起点随机器，CI 容器里可能还没走到 max_age
    runner._repo_synced[url] = time.monotonic() - 3600  # 过期后重新同步
    await runner._ensure_project_repo(payload, max_age=60)
    assert syncs["n"] == 2


async def test_plan_turn_runs_in_baseline(tmp_path, monkeypatch):
    bare, master = _seed_bare(tmp_path)
    url = f"file://{bare}"
    monkeypatch.setattr(Runner, "_crg_sync_bg", lambda self, repo: None)
    monkeypatch.setattr(Runner, "_daemon_register", lambda self, repo: None)

    runner = Runner(workdir=tmp_path / "home")
    seen = await _run_turn(monkeypatch, runner, _payload(9001, url))

    assert seen["result"][0] == "done"
    cwd = Path(seen["cwd"])
    assert cwd == runner._repo_dir(url)
    # 基线钉默认分支：裸仓 HEAD 在 feature/x，问答看到的必须是 master 的内容
    assert _rev(cwd, "HEAD") == master
    assert (cwd / "README.md").read_text(encoding="utf-8") == "# repo\n"
    # 不占 worktree
    assert not (tmp_path / "home" / "worktrees").exists()


async def test_plan_turn_uses_branch_base_ref(tmp_path, monkeypatch):
    """方案讨论按每仓 base_ref 检出分支基线，且不移动共享常驻仓 HEAD。"""
    bare, master = _seed_bare(tmp_path)
    feature = _bare_rev(bare, "refs/heads/feature/x")
    url = f"file://{bare}"
    monkeypatch.setattr(Runner, "_crg_sync_bg", lambda self, repo: None)
    monkeypatch.setattr(Runner, "_daemon_register", lambda self, repo: None)

    runner = Runner(workdir=tmp_path / "home")
    payload = _payload(9101, url)
    payload["repos"] = [_repo_entry("repo", "team/repo", url, base_ref="feature/x")]
    seen = await _run_turn(monkeypatch, runner, payload)

    assert seen["result"][0] == "done"
    cwd = Path(seen["cwd"])
    shared = runner._repo_dir(url)
    assert cwd != shared
    assert _rev(cwd, "HEAD") == feature
    assert (cwd / "README.md").read_text(encoding="utf-8") == "# repo\nfeature\n"
    assert _rev(shared, "HEAD") == master
    assert (shared / "README.md").read_text(encoding="utf-8") == "# repo\n"
    add_dirs = [seen["args"][i + 1] for i, a in enumerate(seen["args"]) if a == "--add-dir"]
    assert str(cwd) in add_dirs


async def test_plan_turn_uses_tag_base_ref(tmp_path, monkeypatch):
    """base_ref 可以是 tag：正确解析 refs/tags 并检出 tag 指向的 commit。"""
    bare, master = _seed_bare(tmp_path)
    tag = _bare_rev(bare, "refs/tags/v1.0")
    feature = _bare_rev(bare, "refs/heads/feature/x")
    assert tag not in (master, feature)
    url = f"file://{bare}"
    monkeypatch.setattr(Runner, "_crg_sync_bg", lambda self, repo: None)
    monkeypatch.setattr(Runner, "_daemon_register", lambda self, repo: None)

    runner = Runner(workdir=tmp_path / "home")
    payload = _payload(9102, url)
    payload["repos"] = [_repo_entry("repo", "team/repo", url, base_ref="v1.0")]
    seen = await _run_turn(monkeypatch, runner, payload)

    assert seen["result"][0] == "done"
    cwd = Path(seen["cwd"])
    assert _rev(cwd, "HEAD") == tag
    assert (cwd / "README.md").read_text(encoding="utf-8") == "# repo\ntag\n"
    assert _rev(runner._repo_dir(url), "HEAD") == master


async def test_plan_turn_branch_wins_over_same_name_tag(tmp_path, monkeypatch):
    """同名分支与 tag 同时存在时分支优先（与开发任务的 _resolve_base_ref 一致）。"""
    bare, master = _seed_bare(tmp_path)
    feature = _bare_rev(bare, "refs/heads/feature/x")
    subprocess.run(
        ["git", "--git-dir", str(bare), "tag", "feature/x", master], check=True
    )
    url = f"file://{bare}"
    monkeypatch.setattr(Runner, "_crg_sync_bg", lambda self, repo: None)
    monkeypatch.setattr(Runner, "_daemon_register", lambda self, repo: None)

    runner = Runner(workdir=tmp_path / "home")
    payload = _payload(9103, url)
    payload["repos"] = [_repo_entry("repo", "team/repo", url, base_ref="feature/x")]
    seen = await _run_turn(monkeypatch, runner, payload)

    assert seen["result"][0] == "done"
    assert _rev(Path(seen["cwd"]), "HEAD") == feature


async def test_plan_turn_missing_base_ref_falls_back_to_default_branch(tmp_path, monkeypatch):
    """旧 payload/缺 base_ref 的仓沿用常驻仓并钉 default_branch。"""
    bare, master = _seed_bare(tmp_path)
    url = f"file://{bare}"
    monkeypatch.setattr(Runner, "_crg_sync_bg", lambda self, repo: None)
    monkeypatch.setattr(Runner, "_daemon_register", lambda self, repo: None)

    runner = Runner(workdir=tmp_path / "home")
    payload = _payload(9104, url)
    payload["repos"] = [_repo_entry("repo", "team/repo", url, base_ref="")]
    seen = await _run_turn(monkeypatch, runner, payload)

    assert seen["result"][0] == "done"
    cwd = Path(seen["cwd"])
    assert cwd == runner._repo_dir(url)
    assert _rev(cwd, "HEAD") == master
    assert (cwd / "README.md").read_text(encoding="utf-8") == "# repo\n"


async def test_plan_turn_multi_repo_each_base_ref(tmp_path, monkeypatch):
    """多仓各自 base_ref 独立生效（主仓分支 + 关联仓 tag），cwd/提示/--add-dir 指向各自基线。"""
    bare_a, master_a = _seed_bare(tmp_path / "a")
    bare_b, master_b = _seed_bare(tmp_path / "b")
    feature_a = _bare_rev(bare_a, "refs/heads/feature/x")
    tag_b = _bare_rev(bare_b, "refs/tags/v1.0")
    url_a, url_b = f"file://{bare_a}", f"file://{bare_b}"
    monkeypatch.setattr(Runner, "_crg_sync_bg", lambda self, repo: None)
    monkeypatch.setattr(Runner, "_daemon_register", lambda self, repo: None)

    runner = Runner(workdir=tmp_path / "home")
    payload = _payload(9105, url_a)
    payload["repos"] = [
        _repo_entry("repo", "team/app", url_a, base_ref="feature/x"),
        _repo_entry("repo", "team/web", url_b, role="related", base_ref="v1.0"),
    ]
    seen = await _run_turn(monkeypatch, runner, payload)

    assert seen["result"][0] == "done"
    cwd = Path(seen["cwd"])
    assert _rev(cwd, "HEAD") == feature_a
    assert (cwd / "README.md").read_text(encoding="utf-8") == "# repo\nfeature\n"
    prompt = seen["prompt"]
    assert "涉及 2 个仓库" in prompt
    related_line = next(
        line for line in prompt.splitlines() if line.startswith("- team/web（关联仓）：基线 ")
    )
    related = Path(related_line.split("：基线 ", 1)[1])
    assert related != cwd
    assert _rev(related, "HEAD") == tag_b
    assert (related / "README.md").read_text(encoding="utf-8") == "# repo\ntag\n"
    assert str(cwd) in prompt and str(related) in prompt
    assert "repo_root" in prompt
    add_dirs = [seen["args"][i + 1] for i, a in enumerate(seen["args"]) if a == "--add-dir"]
    assert str(cwd) in add_dirs and str(related) in add_dirs
    assert _rev(runner._repo_dir(url_a), "HEAD") == master_a
    assert _rev(runner._repo_dir(url_b), "HEAD") == master_b


async def test_plan_turn_concurrent_different_base_refs_isolated(tmp_path, monkeypatch):
    """同一仓两个并发方案轮用不同 base_ref：各自目录/内容不变，共享仓 HEAD 仍为默认分支。"""
    bare, master = _seed_bare(tmp_path)
    url = f"file://{bare}"
    monkeypatch.setattr(Runner, "_crg_sync_bg", lambda self, repo: None)
    monkeypatch.setattr(Runner, "_daemon_register", lambda self, repo: None)
    runner = Runner(workdir=tmp_path / "home")
    both = asyncio.Event()
    entered = 0
    seen: dict[str, dict] = {}
    lock = asyncio.Lock()

    async def fake_run_claude(args, env, *, cwd=None, prompt=None, partial=False):
        nonlocal entered
        async with lock:
            path = Path(cwd)
            seen[prompt] = {
                "cwd": path,
                "head": _rev(path, "HEAD"),
                "before": (path / "README.md").read_text(encoding="utf-8"),
            }
            entered += 1
            if entered == 2:
                both.set()
        await asyncio.wait_for(both.wait(), 5)
        seen[prompt]["after"] = (path / "README.md").read_text(encoding="utf-8")
        yield {"kind": "result", "text": "答"}

    async def noop_emit(*_a, **_k):
        return None

    async def fake_result(*_a, **_k):
        return None

    monkeypatch.setattr(runner_mod, "run_claude", fake_run_claude)
    monkeypatch.setattr(runner, "_emit", noop_emit)
    monkeypatch.setattr(runner, "_result", fake_result)

    payloads = []
    for req_id, base_ref in ((9111, "feature/x"), (9112, "v1.0")):
        p = _payload(req_id, url)
        p["prompt"] = f"q{req_id}"
        p["repos"] = [_repo_entry("repo", "team/repo", url, base_ref=base_ref)]
        payloads.append(p)
    await asyncio.wait_for(
        asyncio.gather(*(runner._exec_plan_turn(i + 1, p) for i, p in enumerate(payloads))),
        15,
    )

    assert entered == 2
    a, b = seen["q9111"], seen["q9112"]
    assert a["cwd"] != b["cwd"]
    assert a["head"] == _bare_rev(bare, "refs/heads/feature/x")
    assert b["head"] == _bare_rev(bare, "refs/tags/v1.0")
    assert a["before"] == a["after"] == "# repo\nfeature\n"
    assert b["before"] == b["after"] == "# repo\ntag\n"
    shared = runner._repo_dir(url)
    assert _rev(shared, "HEAD") == master
    assert (shared / "README.md").read_text(encoding="utf-8") == "# repo\n"


async def test_plan_turn_branch_base_ref_moves_updates_baseline_and_crg(tmp_path, monkeypatch):
    """分支 base_ref 远端前进后：复用同一基线目录、强制检出到新 sha，并触发 CRG 同步。"""
    bare, master = _seed_bare(tmp_path)
    url = f"file://{bare}"
    syncs: list[str] = []
    monkeypatch.setattr(Runner, "_crg_sync_bg", lambda self, repo: syncs.append(str(repo)))
    monkeypatch.setattr(Runner, "_daemon_register", lambda self, repo: None)
    runner = Runner(workdir=tmp_path / "home")
    payload = _payload(9120, url)
    payload["repos"] = [_repo_entry("repo", "team/repo", url, base_ref="feature/x")]

    first = await runner._prepare_repos(payload)
    baseline = Path(first[0]["repo"])
    old = _bare_rev(bare, "refs/heads/feature/x")
    assert _rev(baseline, "HEAD") == old
    assert syncs.count(str(baseline)) == 1

    seed = tmp_path / "seed"
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
    (seed / "README.md").write_text("# repo\nfeature v2\n", encoding="utf-8")
    subprocess.run([*git, "commit", "-qam", "feat2"], cwd=seed, check=True)
    new = _rev(seed, "HEAD")
    subprocess.run(["git", "push", "-q", str(bare), "feature/x"], cwd=seed, check=True)

    runner._repo_synced[url] = time.monotonic() - 3600  # 过期后重新 fetch
    second = await runner._prepare_repos(payload)
    assert second[0]["error"] == ""
    assert second[0]["repo"] == str(baseline)
    assert _rev(baseline, "HEAD") == new and new != old
    assert (baseline / "README.md").read_text(encoding="utf-8") == "# repo\nfeature v2\n"
    assert syncs.count(str(baseline)) == 2
    assert _rev(runner._repo_dir(url), "HEAD") == master


async def test_plan_turn_base_ref_fetches_when_ttl_skips_sync(tmp_path, monkeypatch):
    """TTL 内新出现在远端的分支：首次解析不到时强制 fetch 再试，而不是误报不存在。"""
    bare, master = _seed_bare(tmp_path)
    url = f"file://{bare}"
    monkeypatch.setattr(Runner, "_crg_sync_bg", lambda self, repo: None)
    monkeypatch.setattr(Runner, "_daemon_register", lambda self, repo: None)
    runner = Runner(workdir=tmp_path / "home")
    warm = _payload(9130, url)
    warm["repos"] = [_repo_entry("repo", "team/repo", url)]
    await runner._prepare_repos(warm)
    assert url in runner._repo_synced

    seed = tmp_path / "seed"
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "checkout", "-qb", "release/z", "master"], cwd=seed, check=True)
    (seed / "README.md").write_text("# repo\nrelease\n", encoding="utf-8")
    subprocess.run([*git, "commit", "-qam", "release"], cwd=seed, check=True)
    release = _rev(seed, "HEAD")
    subprocess.run(["git", "push", "-q", str(bare), "release/z"], cwd=seed, check=True)

    payload = _payload(9131, url)
    payload["repos"] = [_repo_entry("repo", "team/repo", url, base_ref="release/z")]
    prepared = await runner._prepare_repos(payload)
    assert prepared[0]["error"] == ""
    cwd = Path(prepared[0]["repo"])
    assert _rev(cwd, "HEAD") == release
    assert (cwd / "README.md").read_text(encoding="utf-8") == "# repo\nrelease\n"
    assert _rev(runner._repo_dir(url), "HEAD") == master


async def test_plan_turn_falls_back_when_repo_unreachable(tmp_path, monkeypatch):
    monkeypatch.setattr(Runner, "_crg_sync_bg", lambda self, repo: None)
    monkeypatch.setattr(Runner, "_daemon_register", lambda self, repo: None)

    runner = Runner(workdir=tmp_path / "home")
    seen = await _run_turn(monkeypatch, runner, _payload(9002, f"file://{tmp_path}/missing.git"))

    assert seen["result"][0] == "done"
    assert Path(seen["cwd"]) == tmp_path / "home" / "docs" / "req-9002"
    assert Path(seen["cwd"]).is_dir()


async def test_plan_turn_adds_docs_and_attachments_read_dirs(tmp_path, monkeypatch):
    """文档/附件目录在 cwd 之外：--add-dir 才读得到，原始路径写进提示（不改写内容）。"""
    docx_raw = b"PK\x03\x04fake-docx"

    class FakeResp:
        def __init__(self, content: bytes):
            self.content = content

        def raise_for_status(self):
            pass

    class FakeClient:
        async def get(self, path):
            if path.endswith("/attachments/9/raw"):
                return FakeResp(b"\x89PNG\r\n")
            return FakeResp(docx_raw)

    runner = Runner(workdir=tmp_path / "home")
    runner.client = FakeClient()
    payload = _payload(9300)
    payload["docs"] = [{"id": 1, "filename": "需求.docx"}]
    payload["attachments"] = [{"id": 9, "filename": "截图.png"}]
    seen = await _run_turn(monkeypatch, runner, payload)

    assert seen["result"][0] == "done"
    args = seen["args"]
    add_dirs = [args[i + 1] for i, a in enumerate(args) if a == "--add-dir"]
    docs_dir = tmp_path / "home" / "docs" / "req-9300"
    att_dir = tmp_path / "home" / "attachments" / "req-9300"
    assert str(docs_dir) in add_dirs and str(att_dir) in add_dirs
    assert str(docs_dir / "需求.docx") in seen["prompt"]
    assert "python -m vega.office_read docx" in seen["prompt"]
    assert (docs_dir / "需求.docx").read_bytes() == docx_raw
    assert not (docs_dir / "需求.docx.txt").exists()
    assert (att_dir / "9-截图.png").exists()


async def test_plan_turn_prepares_every_repo_and_survives_one_failure(tmp_path, monkeypatch):
    """多仓方案轮：每个仓各自检出，cwd 用主仓基线；单仓拉不到只标注、不拖垮整轮。"""
    bare, master = _seed_bare(tmp_path / "a")
    primary_url = f"file://{bare}"
    monkeypatch.setattr(Runner, "_crg_sync_bg", lambda self, repo: None)
    monkeypatch.setattr(Runner, "_daemon_register", lambda self, repo: None)

    runner = Runner(workdir=tmp_path / "home")
    payload = _payload(9003, primary_url)
    payload["repos"] = [
        {
            "system_id": 1,
            "name": "repo",
            "path": "team/repo",
            "role": "primary",
            "git_http_url": primary_url,
            "default_branch": "master",
        },
        {
            "system_id": 2,
            "name": "svc2",
            "path": "team/svc2",
            "role": "related",
            "git_http_url": f"file://{tmp_path}/missing.git",
            "default_branch": "master",
        },
    ]
    seen = await _run_turn(monkeypatch, runner, payload)

    assert seen["result"][0] == "done"
    assert Path(seen["cwd"]) == runner._repo_dir(primary_url)
    assert _rev(Path(seen["cwd"]), "HEAD") == master
    prompt = seen["prompt"]
    assert "涉及 2 个仓库" in prompt
    assert "team/repo（主仓）" in prompt
    assert "team/svc2（关联仓）：基线 未能检出" in prompt
    # 拉不到的仓不能挡住主仓的基线可见性
    assert str(runner._repo_dir(primary_url)) in prompt
    assert "repo_root" in prompt and "关联仓" in prompt


async def test_plan_turn_adds_related_repo_and_workspace_read_dirs(tmp_path, monkeypatch):
    """多仓方案的关联仓基线不在 cwd 里：逐仓与工作区根都进 --add-dir（只读白名单不变）。"""
    bare_a, _ = _seed_bare(tmp_path / "a")
    bare_b, _ = _seed_bare(tmp_path / "b")
    monkeypatch.setattr(Runner, "_crg_sync_bg", lambda self, repo: None)
    monkeypatch.setattr(Runner, "_daemon_register", lambda self, repo: None)

    runner = Runner(workdir=tmp_path / "home")
    payload = _payload(9301, f"file://{bare_a}")
    payload["repos"] = [
        {
            "system_id": 1,
            "name": "app",
            "path": "team/app",
            "role": "primary",
            "git_http_url": f"file://{bare_a}",
            "default_branch": "master",
        },
        {
            "system_id": 2,
            "name": "web",
            "path": "team/web",
            "role": "related",
            "git_http_url": f"file://{bare_b}",
            "default_branch": "master",
        },
    ]
    seen = await _run_turn(monkeypatch, runner, payload)

    assert seen["result"][0] == "done"
    args = seen["args"]
    add_dirs = [args[i + 1] for i, a in enumerate(args) if a == "--add-dir"]
    assert str(runner._repo_dir(f"file://{bare_b}")) in add_dirs
    assert str(runner.workspace) in add_dirs
    tools = args[args.index("--allowedTools") + 1].split(",")
    assert "Write" not in tools and "Edit" not in tools and "Bash" not in tools


async def test_plan_payload_carries_repo(client, db, seeded):
    from conftest import login_as

    token, _ = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    seeded["project"].dev_base_branch = "dev/1.7.8"
    await db.commit()

    r = await client.post("/api/requirements", json={"system_id": seeded["project"].id, "title": "问答基线"})
    assert r.status_code == 200, r.text
    req_id = r.json()["id"]
    assert (await client.post(f"/api/requirements/{req_id}/claim")).status_code == 200
    r = await client.post(f"/api/requirements/{req_id}/plan/messages", json={"content": "入口在哪"})
    assert r.status_code == 200, r.text

    await db.commit()
    task = await db.scalar(
        select(RunnerTask).where(RunnerTask.requirement_id == req_id).order_by(RunnerTask.id.desc()).limit(1)
    )
    assert task is not None
    assert task.payload["git_http_url"] == "http://gitlab.test/team/repo.git"
    assert task.payload["default_branch"] == "master"
    assert task.payload["repos"][0]["base_ref"] == "dev/1.7.8"
    assert task.payload["repos"][0]["default_branch"] == "master"
    raw = decrypt(get_settings().secret_key, task.secrets)
    assert raw is not None
    assert json.loads(raw)["git_token"] == "gl-token"
    task.status = "done"
    await db.commit()

    # 迭代分支快照优先于系统 dev_base_branch
    req = await db.get(Requirement, req_id)
    req.iteration_branches = {str(seeded["project"].id): "feature/iter"}
    await db.commit()
    r = await client.post(f"/api/requirements/{req_id}/plan/messages", json={"content": "再看一次"})
    assert r.status_code == 200, r.text
    await db.commit()
    task2 = await db.scalar(
        select(RunnerTask).where(RunnerTask.requirement_id == req_id).order_by(RunnerTask.id.desc()).limit(1)
    )
    assert task2 is not None and task2.id != task.id
    assert task2.payload["repos"][0]["base_ref"] == "feature/iter"

    # 收尾：别把排队任务留给后面的 /runner/next 用例
    task2.status = "done"
    await db.commit()


def test_plan_and_doc_rules_direct_crg_tools():
    from vega.routers.requirements import _DOC_RULE, _PLAN_RULE

    for rule in (_PLAN_RULE, _DOC_RULE):
        assert "mcp__code-review-graph__semantic_search_nodes_tool" in rule
        assert "mcp__code-review-graph__query_graph_tool" in rule
        assert "mcp__code-review-graph__get_impact_radius_tool" in rule
        assert "repo_root" in rule
        assert "不要一上来就用 Grep/Read" in rule
        assert "查看文件与仓库只用 Read/Grep" not in rule

def test_plan_args_use_hook_with_readonly_bash_fallback_and_new_prompt():
    """plan_args 补上只读 Bash 兜底（与评审档一致）；提示词改为说明 hook 放行只读语法。"""
    from vega.claude import _DIALOG_TOOLS_PROMPT, _READONLY_BASH, egm_review_args, egm_plan_args

    args = plan_args("sid", False)
    tools = args[args.index("--allowedTools") + 1].split(",")
    for rule in _READONLY_BASH.split(","):
        assert rule in tools, rule
    assert "Bash" not in tools
    assert "Bash(cd *)" not in tools
    assert "--dangerously-skip-permissions" not in args
    prompt = args[args.index("--append-system-prompt") + 1]
    for kw in (
        "for 字面量循环",
        "$(...)",
        "cd <目录> && git",
        "git grep",
        "reflog",
        "cwd 外路径",
        "PreToolUse",
        "输出重定向到文件",
        "find -exec",
        "不要落临时文件",
    ):
        assert kw in prompt, kw
    # 已过时的「禁止 Bash 探索/不要写 for/不要 cd」约束必须移除
    assert "不要写 for" not in _DIALOG_TOOLS_PROMPT
    assert "不要用 Bash 做目录遍历" not in _DIALOG_TOOLS_PROMPT
    assert "不要 cd" not in _DIALOG_TOOLS_PROMPT
    # plan 模式带 _DIALOG_TOOLS_PROMPT；EGM 方案/评审档补上只读 hook 策略说明
    plan_prompt = plan_args("sid", False, permission_mode="plan")
    assert "PreToolUse" in plan_prompt[plan_prompt.index("--append-system-prompt") + 1]
    for a in (
        egm_plan_args("sid", False, "/tmp/art"),
        egm_review_args("sid", "/tmp/art"),
    ):
        p = a[a.index("--append-system-prompt") + 1]
        assert "只读 Bash 策略" in p and "PreToolUse hook" in p
    # 旧占位符式白名单规则没回来：新增只读命令只改 readonly_guard
    assert not any(t.startswith("Bash(git grep") for t in tools)


async def test_run_claude_sets_readonly_hook_env_only_for_readonly_stages(monkeypatch, tmp_path):
    """只读阶段（含 --allowedTools 且未 skip）注入只读 hook env；开发任务只开 RTK。"""
    from vega.claude import dev_args, egm_job_args, egm_review_args, light_review_args, run_claude
    from vega.claude import review_args

    monkeypatch.setenv("VEGA_BILI_DISABLED", "1")
    stub = tmp_path / "claude-env-stub"
    stub.write_text(
        f"#!{sys.executable}\n"
        "import json, os\n"
        "keys = ('VEGA_RTK_ACTIVE', 'VEGA_READONLY_ACTIVE', 'VEGA_READONLY_CURL_PREFIXES', "
        "'VEGA_READONLY_PYTHON', 'VEGA_READONLY_PYTHONPATH')\n"
        "payload = {k: os.environ.get(k) for k in keys}\n"
        "print(json.dumps({'type': 'result', 'result': json.dumps(payload), 'is_error': False}), flush=True)\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    monkeypatch.setattr(get_settings(), "claude_bin", str(stub))
    env_extra = {
        "ANTHROPIC_BASE_URL": "http://127.0.0.1:8096/claude-code/default",
        "ANTHROPIC_API_KEY": "sk-test",
    }

    async def env_for(args: list[str]) -> dict:
        evts = [e async for e in run_claude(args, env_extra, prompt="hi")]
        return json.loads(next(e for e in evts if e["kind"] == "result")["text"])

    am = "http://am.internal:9000"
    for args in (
        plan_args("sid", False, am_url=am),
        light_review_args("sid", str(tmp_path / "art"), am_url=am),
        egm_review_args("sid", str(tmp_path / "art"), am_url=am),
    ):
        got = await env_for(args)
        assert got["VEGA_READONLY_ACTIVE"] == "1"
        assert got["VEGA_RTK_ACTIVE"] is None
        assert got["VEGA_READONLY_PYTHON"] == sys.executable
        assert got["VEGA_READONLY_PYTHONPATH"] == str(Path(__file__).resolve().parents[1])
        prefixes = got["VEGA_READONLY_CURL_PREFIXES"].split("\n")
        assert f"{am}/memory-bridge/" in prefixes
        assert f"{am}/skill-bridge/" in prefixes
        assert any(p.endswith("/v3/tools/") for p in prefixes)

    dev = await env_for(dev_args("sid"))
    assert dev["VEGA_RTK_ACTIVE"] == "1"
    assert dev["VEGA_READONLY_ACTIVE"] is None
    assert dev["VEGA_READONLY_CURL_PREFIXES"] is None

    # 禁工具的 MR 初审没有 Bash：不开只读 hook
    plain = await env_for(review_args("sid"))
    assert plain["VEGA_READONLY_ACTIVE"] is None
    assert plain["VEGA_RTK_ACTIVE"] is None

    # egm_job_args 有 --allowedTools 但不含 Bash：不开只读 hook，避免误授予 Bash
    job = await env_for(egm_job_args("sid", str(tmp_path / "art")))
    assert job["VEGA_READONLY_ACTIVE"] is None
