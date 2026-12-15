"""只读问答：跑在常驻基线目录（不占 worktree）、仓库不可达退到需求文档目录、
基线 HEAD 只钉默认分支、工具白名单不再整体放行 Bash。"""

from __future__ import annotations

import json
import subprocess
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
