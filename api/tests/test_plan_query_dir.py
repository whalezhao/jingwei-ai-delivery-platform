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
    assert {"Read", "Grep", "Glob", "LS"} <= set(tools)
    # AM proxy 注入的 <knowledge_tools>/<skill_tools> 都要求用 Bash curl，不放行会每轮被审批拒
    assert any("memory-bridge" in t for t in tools)
    assert any("skill-bridge" in t for t in tools)
    assert f"Bash(curl *{get_settings().am_knowledge_base_url}/v3/tools/*)" in tools


def test_plan_args_allow_crg_read_tools_and_cap_turns():
    """方案讨论要能查现有实现：放行 CRG 只读工具，同时不给建图/写工具。"""
    args = plan_args("sid", False)
    tools = args[args.index("--allowedTools") + 1].split(",")
    assert "LSP" in tools
    assert "Bash(git log *)" in tools
    assert not any(t.startswith("Bash(git grep") for t in tools)
    assert "mcp__code-review-graph__get_minimal_context_tool" in tools
    assert "mcp__code-review-graph__semantic_search_nodes_tool" in tools
    assert "mcp__code-review-graph__build_or_update_graph_tool" not in tools
    assert args[args.index("--setting-sources") + 1] == "user"
    assert args[args.index("--max-turns") + 1] == "80"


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
    from vega.claude import _PLAN_MODE_PROMPT

    args = plan_args("sid", False, permission_mode="plan")
    assert args[args.index("--append-system-prompt") + 1] == _PLAN_MODE_PROMPT
    # 提示里明确寒暄直接答，避免「你好」也被当成仓库调研任务
    assert "寒暄" in _PLAN_MODE_PROMPT and "## 计划" in _PLAN_MODE_PROMPT
    tools = args[args.index("--allowedTools") + 1].split(",")
    assert "Bash" not in tools and "Write" not in tools and "Edit" not in tools
    # 其他模式不带这段提示
    assert "--append-system-prompt" not in plan_args("sid", False)
    assert "--append-system-prompt" not in plan_args("sid", False, permission_mode="acceptEdits")


def test_plan_args_strict_mcp_only_crg(tmp_path, monkeypatch):
    """每轮只加载 CRG 这一个 MCP（省 serena 冷启动），定义仍来自 runner 的 .claude.json。"""
    crg = {"command": "code-review-graph", "args": ["mcp"], "env": {"CRG_OPENAI_MODEL": "m"}}
    (tmp_path / ".claude.json").write_text(
        json.dumps({"mcpServers": {"code-review-graph": crg, "serena": {"command": "serena"}}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    args = plan_args("sid", False)
    assert "--strict-mcp-config" in args
    # 单 token 形式：可变长的 --mcp-config 用空格形式会吃掉后面的 prompt
    cfg = next(a for a in args if a.startswith("--mcp-config="))
    assert json.loads(cfg.split("=", 1)[1]) == {"mcpServers": {"code-review-graph": crg}}
    assert "--mcp-config" not in args

    # 常驻 HTTP server 的 URL 优先于 .claude.json 里的 stdio 定义（同一份工具表）
    url = "http://127.0.0.1:34567/mcp"
    args = plan_args("sid", False, crg_url=url)
    cfg = next(a for a in args if a.startswith("--mcp-config="))
    assert json.loads(cfg.split("=", 1)[1]) == {
        "mcpServers": {"code-review-graph": {"type": "http", "url": url}}
    }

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
