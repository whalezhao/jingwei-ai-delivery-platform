"""只读问答：跑在常驻基线目录（不占 worktree）、仓库不可达退到需求文档目录、
基线 HEAD 只钉默认分支、工具白名单不再整体放行 Bash。"""

from __future__ import annotations

import asyncio
import json
import subprocess
import time
from pathlib import Path

from sqlalchemy import select

from vega import runner as runner_mod
from vega.claude import plan_args
from vega.config import get_settings
from vega.crypto import decrypt
from vega.models import RunnerTask
from vega.runner import Runner


def _rev(cwd: Path, ref: str) -> str:
    return subprocess.run(["git", "rev-parse", ref], cwd=str(cwd), capture_output=True, text=True).stdout.strip()


def _seed_bare(root: Path) -> tuple[Path, str]:
    """裸仓的 HEAD 故意停在 feature/x：默认分支 master 只能靠 fetch 补出来。"""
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
    bare = root / "repo.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(bare)], check=True)
    return bare, master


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
    raw = decrypt(get_settings().secret_key, task.secrets)
    assert raw is not None
    assert json.loads(raw)["git_token"] == "gl-token"

    # 收尾：别把排队任务留给后面的 /runner/next 用例
    task.status = "done"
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
