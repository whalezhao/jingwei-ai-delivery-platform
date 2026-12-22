"""EGM 接入：argv 权限档、方案轮技能注入与产物回传、评审结论必须来自报告文件。"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from vega import runner as runner_mod
from vega.claude import egm_job_args, egm_plan_args, egm_review_args, light_review_args
from vega.config import get_settings
from vega.runner import Runner


@pytest.fixture(autouse=True)
def _fake_gitlab_refs(monkeypatch):
    """建系统会校验分支/tag 是否存在：默认 mock GitLab refs 查询。"""
    from vega.gitlab import GitlabClient

    async def fake_branches(self, client, project_id):
        return [{"name": n} for n in ("master", "main", "develop", "release", "nightly", "hotfix")]

    async def fake_tags(self, client, project_id):
        return [{"name": "v1.0"}]

    monkeypatch.setattr(GitlabClient, "list_branches", fake_branches)
    monkeypatch.setattr(GitlabClient, "list_tags", fake_tags)


def _tools(args: list[str]) -> list[str]:
    return args[args.index("--allowedTools") + 1].split(",")


def test_egm_args_are_shaped_for_the_skills():
    plugin = get_settings().egm_plugin_dir
    for args in (
        egm_plan_args("sid", False, "/tmp/art"),
        egm_review_args("sid", "/tmp/art"),
        egm_job_args("sid", "/tmp/art", work_dir="/tmp/wt"),
    ):
        tools = _tools(args)
        assert "Agent" in tools
        assert "Bash" not in tools
        assert "--dangerously-skip-permissions" not in args
        assert args[args.index("--plugin-dir") + 1] == plugin
        # 技能要 Read 插件自己的 docs/resources，插件目录必须进工作区
        assert plugin in [args[i + 1] for i, a in enumerate(args) if a == "--add-dir"]
        assert any("EGM artifact directory:" in a for a in args)

    # 方案轮放开 git 只读（查历史/跨分支）；项目任务仍不开
    assert "Bash(git log *)" in _tools(egm_plan_args("sid", False, "/tmp/art"))
    # AM proxy 注入的技能/知识检索通道同样是 Bash curl，不放行会被反复拒绝
    egm_tools = _tools(egm_plan_args("sid", False, "/tmp/art"))
    assert any("skill-bridge" in t for t in egm_tools)
    assert f"Bash(curl *{get_settings().am_knowledge_base_url}/v3/tools/*)" in egm_tools

    # 写权限只落在产物目录；bootstrap 另外只放任务独占 worktree
    assert any(t.startswith("Write(") and t.endswith("/art/**)") for t in _tools(egm_plan_args("sid", False, "/tmp/art")))
    job = _tools(egm_job_args("sid", "/tmp/art", work_dir="/tmp/wt"))
    assert any("/art/**)" in t for t in job)
    assert any(t.startswith("Write(") and "/wt/**)" in t for t in job)

    # 文档/附件目录只加 --add-dir，不获得写权限
    extra = egm_plan_args("sid", False, "/tmp/art", extra_dirs=["/tmp/docs/req-1"])
    assert "/tmp/docs/req-1" in [extra[i + 1] for i, a in enumerate(extra) if a == "--add-dir"]
    assert not any("/tmp/docs/req-1" in t and t.startswith(("Write(", "Edit(")) for t in _tools(extra))


def test_review_args_allow_lsp_and_crg_read_tools():
    """方案评审要能查现有实现：两种评审档都放行 LSP + CRG 只读工具，只加载用户设置。"""
    for args in (
        egm_review_args("sid", "/tmp/art"),
        light_review_args("sid", "/tmp/art", extra_dirs=["/tmp/wt"]),
    ):
        tools = _tools(args)
        assert "LSP" in tools
        assert "mcp__code-review-graph__semantic_search_nodes_tool" in tools
        assert "mcp__code-review-graph__query_graph_tool" in tools
        assert "mcp__code-review-graph__build_or_update_graph_tool" not in tools
        assert args[args.index("--setting-sources") + 1] == "user"
        assert any("code-review-graph" in a for a in args)
        # Claude Code 2.1.351：Write 工具按 Edit 路径规则判权；缺 Edit(art/**) 会拒写报告
        assert any(t.startswith("Edit(") and t.endswith("/art/**)") for t in tools)

    # 关联仓 worktree 也要进 --add-dir，否则 Bash 只读命令被工作目录白名单拦；但不给写权限
    args = light_review_args("sid", "/tmp/art", extra_dirs=["/tmp/wt"])
    assert "/tmp/wt" in [args[i + 1] for i, a in enumerate(args) if a == "--add-dir"]
    assert not any("/tmp/wt" in t and t.startswith(("Write(", "Edit(")) for t in _tools(args))
    assert "--max-turns" not in args


async def test_egm_review_points_crg_at_baseline(tmp_path, monkeypatch):
    """评审在 worktree 里跑，CRG 必须显式指向常驻仓，否则所有工具都是 not_ready。"""
    import contextlib

    from vega.runner import Runner

    runner = Runner(workdir=tmp_path / "home")
    seen: dict = {}
    payload = {
        "requirement_id": 9106,
        "egm_review_id": 3,
        "design_md": "# 方案\n",
        "claude_env": {},
        "git_http_url": "file:///repo",
        "default_branch": "main",
    }

    @contextlib.asynccontextmanager
    async def fake_wt(task_id, payload, ref, *, tag, new_branch=None):
        yield tmp_path / "wt", tmp_path

    async def fake_run_claude(args, env, *, cwd=None, prompt=None, partial=False):
        seen["env"] = dict(env)
        yield {"kind": "result", "text": ""}

    async def noop(*_a, **_k):
        return None

    monkeypatch.setattr(runner, "_worktree_at", fake_wt)
    monkeypatch.setattr(Runner, "_crg_ready", noop)
    monkeypatch.setattr(runner, "_emit", noop)
    monkeypatch.setattr(runner, "_result", noop)
    monkeypatch.setattr(runner_mod, "run_claude", fake_run_claude)

    await runner._exec_egm_review(1, payload)
    assert seen["env"]["CRG_REPO_ROOT"] == str(tmp_path)


def _init_git_repo(path: Path, content: str) -> str:
    path.mkdir(parents=True)
    (path / "module.py").write_text(content, encoding="utf-8")
    git = ["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "init"], check=True)
    return subprocess.run(
        [*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.mark.parametrize("mode", ["light", "egm"])
async def test_egm_review_warms_crg_for_all_repos_and_prompts_baseline_roots(
    tmp_path, monkeypatch, mode
):
    """多仓评审：每个基线仓都预热 CRG，提示词同时给 worktree 与 repo_root 基线路径。"""
    import contextlib

    runner = Runner(workdir=tmp_path / "home")
    baselines = {"primary": tmp_path / "base-app", "related": tmp_path / "base-web"}
    heads = {
        "primary": _init_git_repo(baselines["primary"], "def primary(): pass\n"),
        "related": _init_git_repo(baselines["related"], "def related(): pass\n"),
    }
    for d in baselines.values():
        (d / ".code-review-graph").mkdir()
        (d / ".code-review-graph" / "graph.db").write_bytes(b"")
    wts = {"primary": tmp_path / "wt-app", "related": tmp_path / "wt-web"}
    for d in wts.values():
        d.mkdir()

    @contextlib.asynccontextmanager
    async def fake_wt(task_id, p, ref, *, tag, new_branch=None):
        role = p["role"]
        yield wts[role], baselines[role]

    warmed: list[Path] = []

    async def fake_crg_ready(self, repo, *a, **k):
        warmed.append(Path(repo))

    seen: dict = {}

    async def fake_run_claude(args, env, *, cwd=None, prompt=None, partial=False):
        seen["env"] = dict(env)
        seen["cwd"] = cwd
        seen["prompt"] = prompt
        yield {"kind": "result", "text": ""}

    async def noop(*_a, **_k):
        return None

    monkeypatch.setattr(runner, "_worktree_at", fake_wt)
    monkeypatch.setattr(Runner, "_crg_ready", fake_crg_ready)
    monkeypatch.setattr(runner, "_emit", noop)
    monkeypatch.setattr(runner, "_result", noop)
    monkeypatch.setattr(runner_mod, "run_claude", fake_run_claude)

    payload = {
        "requirement_id": 9120,
        "egm_review_id": 5,
        "design_md": "# 方案\n",
        "review_mode": mode,
        "claude_env": {},
        "repos": [
            {
                "system_id": 1,
                "name": "app",
                "path": "team/app",
                "role": "primary",
                "git_http_url": "file:///repo-app",
                "default_branch": "main",
                "base_sha": heads["primary"],
            },
            {
                "system_id": 2,
                "name": "web",
                "path": "team/web",
                "role": "related",
                "git_http_url": "file:///repo-web",
                "default_branch": "main",
                "base_sha": "f" * 40,
            },
        ],
    }

    await runner._exec_egm_review(11, payload)

    assert set(warmed) == set(baselines.values())
    prompt = seen["prompt"]
    for role in ("primary", "related"):
        assert f"代码工作树 {wts[role]}" in prompt
        assert f"CRG repo_root={baselines[role]}" in prompt
    assert "不是代码工作树路径" in prompt
    assert "主仓与每个关联仓都要传各自的 repo_root" in prompt
    assert "只读查询" in prompt and "不要尝试建图/更新图" in prompt
    # 主仓图与评审提交一致；关联仓图停在默认分支 HEAD，与评审提交不一致要标注未核实
    assert "图与评审检出提交" in prompt
    assert "不一致（未核实该提交）" in prompt
    assert seen["env"]["CRG_REPO_ROOT"] == str(baselines["primary"])
    assert Path(seen["cwd"]) == wts["primary"]


async def test_egm_review_survives_crg_failure_and_notes_missing_graph(tmp_path, monkeypatch):
    """单仓 CRG 预热异常只记日志；无图时提示词明确降级，不影响评审收尾。"""
    import contextlib

    runner = Runner(workdir=tmp_path / "home")
    baseline = tmp_path / "base"
    baseline.mkdir()
    wt = tmp_path / "wt"
    wt.mkdir()

    @contextlib.asynccontextmanager
    async def fake_wt(task_id, p, ref, *, tag, new_branch=None):
        yield wt, baseline

    async def boom(self, repo, *a, **k):
        raise RuntimeError("crg down")

    seen: dict = {}

    async def fake_run_claude(args, env, *, cwd=None, prompt=None, partial=False):
        seen["prompt"] = prompt
        yield {"kind": "result", "text": ""}

    results: list[tuple] = []

    async def fake_result(task_id, status, error=None, data=None):
        results.append((status, error, data))

    async def noop(*_a, **_k):
        return None

    monkeypatch.setattr(runner, "_worktree_at", fake_wt)
    monkeypatch.setattr(Runner, "_crg_ready", boom)
    monkeypatch.setattr(runner, "_emit", noop)
    monkeypatch.setattr(runner, "_result", fake_result)
    monkeypatch.setattr(runner_mod, "run_claude", fake_run_claude)

    payload = {
        "requirement_id": 9121,
        "egm_review_id": 6,
        "design_md": "# 方案\n",
        "review_mode": "light",
        "claude_env": {},
        "repos": [
            {
                "system_id": 1,
                "name": "app",
                "path": "team/app",
                "role": "primary",
                "git_http_url": "file:///repo",
                "default_branch": "main",
                "base_sha": "a" * 40,
            }
        ],
    }
    await runner._exec_egm_review(12, payload)

    assert results and results[0][0] == "done"
    assert f"CRG repo_root={baseline}" in seen["prompt"]
    assert "图不可用（未建立）" in seen["prompt"]


def test_review_baseline_text_includes_crg_root_and_note():
    text = Runner._review_baseline_text(
        [
            {
                "path": "team/app",
                "sha": "abc123",
                "wt": "/wt",
                "repo": "/base",
                "crg_root": "/base",
                "crg_note": "图不可用（未建立）",
            }
        ]
    )
    assert "team/app@abc123" in text
    assert "代码工作树：/wt" in text and "CRG repo_root：/base" in text
    assert "图不可用（未建立）" in text
    assert "不是代码工作树路径" in text


def test_with_repos_explains_baseline_is_crg_root():
    text = Runner._with_repos(
        "PROMPT",
        [
            {"path": "team/app", "role": "primary", "repo": "/base/app", "error": ""},
            {"path": "team/web", "role": "related", "repo": "", "error": "拉取失败"},
        ],
    )
    assert "既是代码检出目录也是该仓的 CRG repo_root" in text
    assert "不要传其他 worktree 路径" in text


def _egm_payload(req_id: int, **kw) -> dict:
    p = {
        "requirement_id": req_id,
        "session_id": "sid",
        "resume": False,
        "prompt": "先做一轮头脑风暴",
        "mode": "plan",
        "docs": [],
        "claude_env": {},
        "egm": "brainstorm",
        "egm_target": "需求A：做点东西",
    }
    p.update(kw)
    return p


async def _fake_claude(monkeypatch, runner: Runner, seen: dict, on_run=None):
    async def fake_run_claude(args, env, *, cwd=None, prompt=None, partial=False):
        seen["args"] = args
        seen["cwd"] = cwd
        seen["prompt"] = prompt
        if on_run:
            on_run(Path(cwd) if cwd else None)
        yield {"kind": "result", "text": "好的"}

    async def noop_emit(*_a, **_k):
        return None

    async def fake_result(task_id, status, error=None, data=None):
        seen["result"] = (status, error, data)

    monkeypatch.setattr(runner_mod, "run_claude", fake_run_claude)
    monkeypatch.setattr(runner, "_emit", noop_emit)
    monkeypatch.setattr(runner, "_result", fake_result)


async def test_egm_plan_turn_injects_skill_and_returns_artifacts(tmp_path, monkeypatch):
    runner = Runner(workdir=tmp_path / "home")
    seen: dict = {}
    payload = _egm_payload(9101)
    art = runner._egm_dir(payload)

    def on_run(_cwd):
        (art / "concepts_brief.md").write_text("# 概念\n", encoding="utf-8")
        (art / "design_draft.md").write_text("# 方案\n", encoding="utf-8")

    await _fake_claude(monkeypatch, runner, seen, on_run)
    await runner._exec_plan_turn(1, payload)

    assert seen["prompt"].startswith("/egm:egm-brainstorm 需求A：做点东西")
    assert "--plugin-dir" in seen["args"]
    status, error, data = seen["result"]
    assert (status, error) == ("done", None)
    assert data["concepts_brief"] == "# 概念\n"
    assert data["design_draft"] == "# 方案\n"


async def test_egm_resolve_hands_skill_file_paths(tmp_path, monkeypatch):
    runner = Runner(workdir=tmp_path / "home")
    seen: dict = {}
    payload = _egm_payload(
        9102, egm="resolve", egm_review_id=77, egm_findings="缺陷一", egm_design_md="# 旧方案\n"
    )

    await _fake_claude(monkeypatch, runner, seen)
    await runner._exec_plan_turn(1, payload)

    art = runner._egm_dir(payload)
    assert "TargetFile: " in seen["prompt"] and str(art / "design_draft.md") in seen["prompt"]
    assert str(art / "findings-77.md") in seen["prompt"]
    assert (art / "findings-77.md").read_text(encoding="utf-8") == "缺陷一"
    assert (art / "design_draft.md").read_text(encoding="utf-8") == "# 旧方案\n"


def _seed_bare(root: Path) -> tuple[Path, str]:
    seed = root / "seed"
    seed.mkdir(parents=True)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q", "-b", "master", str(seed)], check=True)
    (seed / "README.md").write_text("# repo\n", encoding="utf-8")
    subprocess.run([*git, "add", "-A"], cwd=seed, check=True)
    subprocess.run([*git, "commit", "-qm", "init"], cwd=seed, check=True)
    bare = root / "repo.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(bare)], check=True)
    return bare, "master"


async def test_egm_plan_turn_fails_on_dirty_baseline(tmp_path, monkeypatch):
    bare, branch = _seed_bare(tmp_path)
    url = f"file://{bare}"
    monkeypatch.setattr(Runner, "_crg_sync_bg", lambda self, repo: None)
    monkeypatch.setattr(Runner, "_daemon_register", lambda self, repo: None)

    runner = Runner(workdir=tmp_path / "home")
    seen: dict = {}

    def on_run(cwd: Path):
        (cwd / "README.md").write_text("越界写入\n", encoding="utf-8")

    await _fake_claude(monkeypatch, runner, seen, on_run)
    payload = _egm_payload(
        9103, prompt="写方案", git_http_url=url, git_token="", default_branch=branch
    )
    with pytest.raises(RuntimeError, match="写脏了基线仓库"):
        await runner._exec_plan_turn(1, payload)
    # 已跟踪文件被复原，留一个干净基线给后续任务
    assert (Path(seen["cwd"]) / "README.md").read_text(encoding="utf-8") == "# repo\n"


async def test_egm_review_without_report_is_incomplete(tmp_path, monkeypatch):
    runner = Runner(workdir=tmp_path / "home")
    seen: dict = {}
    payload = {
        "requirement_id": 9104,
        "egm_review_id": 1,
        "design_md": "# 方案\n",
        "claude_env": {},
    }

    await _fake_claude(monkeypatch, runner, seen)
    await runner._exec_egm_review(2, payload)

    assert seen["prompt"].startswith("/egm:egm-review ")
    status, _error, data = seen["result"]
    assert status == "done"
    # 没有报告文件 = EGM 自报未完成，绝不能当通过
    assert data["status"] == "incomplete"


async def test_egm_review_with_report_is_reviewed(tmp_path, monkeypatch):
    runner = Runner(workdir=tmp_path / "home")
    seen: dict = {}
    payload = {
        "requirement_id": 9105,
        "egm_review_id": 2,
        "design_md": "# 方案\n",
        "claude_env": {},
    }
    art = runner._egm_dir(payload, "review-3")

    def on_run(_cwd):
        (art / "consolidated_review_report.md").write_text("# 评审结论\n", encoding="utf-8")

    await _fake_claude(monkeypatch, runner, seen, on_run)
    await runner._exec_egm_review(3, payload)

    _status, _error, data = seen["result"]
    assert data["status"] == "reviewed"
    assert data["report_md"] == "# 评审结论\n"


@pytest.mark.parametrize("mode", ["light", "egm"])
async def test_egm_review_downloads_requirement_docs(tmp_path, monkeypatch, mode):
    """轻量/EGM 评审都要拿到定稿需求文档：下载落盘、--add-dir 只读可见、提示词给路径。"""
    from types import SimpleNamespace

    class _DocClient:
        calls: list[str] = []

        async def get(self, path):
            self.calls.append(path)
            return SimpleNamespace(content="# PRD\n".encode(), raise_for_status=lambda: None)

    runner = Runner(workdir=tmp_path / "home")
    runner.client = _DocClient()
    seen: dict = {}
    payload = {
        "requirement_id": 9107,
        "egm_review_id": 4,
        "design_md": "# 方案\n",
        "review_mode": mode,
        "claude_env": {},
        "docs": [{"id": 11, "filename": "PRD.docx"}],
    }

    await _fake_claude(monkeypatch, runner, seen)
    await runner._exec_egm_review(5, payload)

    doc = runner.workdir / "docs" / "req-9107" / "PRD.docx"
    assert doc.read_bytes() == b"# PRD\n"
    assert runner.client.calls == ["/api/runner/requirements/9107/docs/11/raw"]
    prompt = seen["prompt"]
    assert "需求文档已下载到本机" in prompt
    assert str(doc) in prompt
    assert "python -m vega.office_read docx" in prompt
    args = seen["args"]
    add_dirs = [args[i + 1] for i, a in enumerate(args) if a == "--add-dir"]
    assert str(doc.parent) in add_dirs
    tools = _tools(args)
    assert "Skill" in tools and "Bash(python -m vega.office_read *)" in tools
    assert not any(
        str(doc.parent) in t and t.startswith(("Write(", "Edit(")) for t in tools
    )

# ---------- API：发起评审 / 阶段门禁 ----------


async def _login(client, db, seeded):
    from conftest import login_as

    token, _ = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"


async def _claimed_req(client, seeded, title: str) -> int:
    r = await client.post("/api/requirements", json={"system_id": seeded["project"].id, "title": title})
    assert r.status_code == 200, r.text
    req_id = r.json()["id"]
    assert (await client.post(f"/api/requirements/{req_id}/claim")).status_code == 200
    return req_id


async def test_egm_skill_rejected_before_plan_stage(client, db, seeded):
    await _login(client, db, seeded)
    req_id = await _claimed_req(client, seeded, "EGM 阶段门禁")

    # 需求文档还没定稿：聊的是需求，EGM 设计技能拒绝入队
    r = await client.post(
        f"/api/requirements/{req_id}/plan/messages", json={"content": "头脑风暴", "egm": "brainstorm"}
    )
    assert r.status_code == 400 and "EGM" in r.json()["detail"]


async def test_plan_review_requires_version_and_enqueues_task(client, db, seeded):
    from sqlalchemy import select

    from vega.models import RunnerTask

    await _login(client, db, seeded)
    req_id = await _claimed_req(client, seeded, "Goldfish 评审")
    r = await client.post(f"/api/requirements/{req_id}/docs/from-ai", json={"content": "# 需求\n"})
    doc_id = r.json()["id"]
    assert (await client.post(f"/api/requirements/{req_id}/docs/{doc_id}/finalize")).status_code == 200

    # 还没有方案版本：不许评审
    r = await client.post(f"/api/requirements/{req_id}/plan/review", json={})
    assert r.status_code == 400 and "方案版本" in r.json()["detail"]

    r = await client.post(f"/api/requirements/{req_id}/plan-versions", json={"content": "# 方案\n"})
    assert r.status_code == 200, r.text
    vid = r.json()["id"]

    r = await client.post(f"/api/requirements/{req_id}/plan/review", json={"plan_version_id": vid})
    assert r.status_code == 200, r.text
    rev = r.json()
    assert rev["status"] == "running" and rev["plan_version_id"] == vid
    assert rev["mode"] == "light"
    # 允许同一需求并发多轮评审
    r = await client.post(f"/api/requirements/{req_id}/plan/review", json={"plan_version_id": vid})
    assert r.status_code == 200, r.text

    rows = (await client.get(f"/api/requirements/{req_id}/plan/reviews")).json()
    assert {x["id"] for x in rows} == {rev["id"], r.json()["id"]}

    await db.commit()
    tasks = (
        await db.scalars(
            select(RunnerTask).where(RunnerTask.requirement_id == req_id, RunnerTask.type == "egm_review")
        )
    ).all()
    task = next(t for t in tasks if t.payload["egm_review_id"] == rev["id"])
    assert task.payload["design_md"] == "# 方案"
    # 评审 payload 带上定稿需求文档，runner 据此下载给评审 agent 核对 PRD 覆盖
    assert task.payload["docs"] == [{"id": doc_id, "filename": "需求文档.md"}]
    # 收尾：别把排队任务留给后面的 /runner/next 用例
    for t in tasks:
        t.status = "done"
    await db.commit()


def test_parse_findings_reads_severity_headings():
    from vega.routers.runner_api import parse_findings

    report = """# Goldfish Review Report

## Prioritized Findings (Blockers -> Major -> Nits)

### 缺少回滚路径 - Severity: [Blocker]
* **Reviewer Lens:** `structural`
* **Affected Scope:** `Lines 12-18` (回滚设计)
* **Discrepancy Description**: 没有定义失败后的回滚路径。
* **Rationale & Recommendation**: 补一节回滚设计。

### 命名不一致 - Severity: **Major**
* **Affected Scope:** 命名约定
### 文案问题 - Severity: Nit
"""
    rows = parse_findings(report)
    assert [r["severity"] for r in rows] == ["Blocker", "Major", "Nit"]
    assert rows[0]["title"] == "缺少回滚路径"
    assert "12-18" in rows[0]["scope"] and "回滚设计" in rows[0]["scope"]
    assert rows[0]["description"] == "没有定义失败后的回滚路径。"
    assert rows[0]["recommendation"] == "补一节回滚设计。"
    assert rows[1]["scope"] == "命名约定"
    assert rows[2]["scope"] == ""


def test_parse_findings_falls_back_to_severity_marks():
    from vega.routers.runner_api import parse_findings

    rows = parse_findings("- 🔴 Blocker：没有回滚\n- 🟡 Major：命名\n- 🟢 Nit：错别字")
    assert [r["severity"] for r in rows] == ["Blocker", "Major", "Nit"]
    # 旧 EGM 报告用复数标题，也要能按 emoji 标记计数
    old = parse_findings("## 2. 🔴 Blockers（3 项合并去重后）\n- 缺少回滚路径\n")
    assert old is not None and len(old) == 1 and old[0]["severity"] == "Blocker"


def test_parse_findings_light_markdown_blockers():
    """轻量评审报告 `## 阻塞项` 下的 4 条阻塞项必须全部解析出来（本轮返工真实样式）。"""
    from vega.routers.runner_api import parse_findings

    report = """# 方案评审报告

## 阻塞项
- **位置**：方案 3.2 数据迁移
  - **问题**：缺少历史数据回填方案
  - **为什么**：老数据缺字段会导致查询报错
  - **怎么改**：补充一次性回填脚本与幂等校验
- **位置**：api/vega/queue.py
  - **问题**：认领 SQL 未同步 SQLite 分支
  - **为什么**：本地测试行为不一致
  - **怎么改**：同步两套 SQL
- **位置**：方案 4 接口契约
  - **问题**：前端字段名与后端不一致
  - **为什么**：联调会失败
  - **怎么改**：统一字段名
- **位置**：方案 5 回滚
  - **问题**：没有回滚路径
  - **为什么**：上线失败无法恢复
  - **怎么改**：补充回滚步骤

## 建议
- 命名可以更清晰
"""
    rows = parse_findings(report)
    assert rows is not None and len(rows) == 4
    assert [r["severity"] for r in rows] == ["Blocker"] * 4
    assert rows[0]["scope"] == "方案 3.2 数据迁移"
    assert "缺少历史数据回填方案" in rows[0]["description"]
    assert "补充一次性回填脚本" in rows[0]["recommendation"]
    assert rows[3]["scope"] == "方案 5 回滚"


def test_parse_findings_explicit_no_blockers_and_parse_failure():
    from vega.routers.runner_api import parse_findings

    # 明确写「无」或空章节 = 通过（返回 []，不是 None）
    assert parse_findings("## 阻塞项\n- 无\n\n## 建议\n- 略") == []
    assert parse_findings("## 阻塞项\n\n## 建议\n- 略") == []
    # 结构化空 blockers 同样是通过
    assert parse_findings("", {"verdict": "pass", "blockers": []}) == []
    # 空报告 / 无法识别格式 = 解析失败（None），绝不能当通过
    assert parse_findings("") is None
    assert parse_findings("# 评审结论\n只有一段无法归类的话。") is None


def test_parse_findings_structured_blockers_normalized():
    from vega.routers.runner_api import parse_findings

    rows = parse_findings(
        "",
        [
            {
                "title": f"阻塞项 {i}",
                "location": "第 3 章",
                "problem": "问题",
                "why": "原因",
                "fix": "修复",
            }
            for i in range(4)
        ],
    )
    assert rows is not None and len(rows) == 4
    assert rows[0] == {
        "title": "阻塞项 0",
        "severity": "Blocker",
        "scope": "第 3 章",
        "description": "问题\n原因：原因",
        "recommendation": "修复",
    }


async def test_light_review_reads_findings_json_artifact(tmp_path, monkeypatch):
    """light 评审读取 findings.json（4 个 blockers）随 data.findings 传回，report_md 保持不变。"""
    runner = Runner(workdir=tmp_path / "home")
    seen: dict = {}
    payload = {
        "requirement_id": 9110,
        "egm_review_id": 4,
        "design_md": "# 方案\n",
        "review_mode": "light",
        "claude_env": {},
    }
    blockers = [
        {"title": f"阻塞 {i}", "location": "章节", "problem": "问题", "why": "原因", "fix": "改法"}
        for i in range(4)
    ]

    def on_run(cwd: Path):
        (cwd / "consolidated_review_report.md").write_text(
            "# 评审报告\n\n## 阻塞项\n- 详见 findings.json\n", encoding="utf-8"
        )
        (cwd / "findings.json").write_text(
            json.dumps({"verdict": "blockers", "blockers": blockers, "suggestions": []}, ensure_ascii=False),
            encoding="utf-8",
        )

    await _fake_claude(monkeypatch, runner, seen, on_run)
    await runner._exec_egm_review(5, payload)

    status, _error, data = seen["result"]
    assert status == "done"
    assert data["status"] == "reviewed"
    assert len(data["findings"]) == 4
    assert data["findings"][0]["title"] == "阻塞 0"
    assert data["report_md"] == "# 评审报告\n\n## 阻塞项\n- 详见 findings.json\n"
    assert "findings.json" in seen["prompt"]


async def test_light_review_without_findings_json_returns_none_for_markdown_fallback(
    tmp_path, monkeypatch
):
    """light 评审没有 findings.json 时 data.findings=None，交给后端解析 Markdown 兜底。"""
    runner = Runner(workdir=tmp_path / "home")
    seen: dict = {}
    payload = {
        "requirement_id": 9111,
        "egm_review_id": 5,
        "design_md": "# 方案\n",
        "review_mode": "light",
        "claude_env": {},
    }

    def on_run(cwd: Path):
        (cwd / "consolidated_review_report.md").write_text(
            "# 评审\n\n## 阻塞项\n- 无\n", encoding="utf-8"
        )

    await _fake_claude(monkeypatch, runner, seen, on_run)
    await runner._exec_egm_review(6, payload)

    _status, _error, data = seen["result"]
    assert data["status"] == "reviewed"
    assert data["findings"] is None
    assert "## 阻塞项" in data["report_md"]


async def test_finish_review_structured_blockers_counts_four(db, seeded, monkeypatch):
    from types import SimpleNamespace

    from vega.models import PlanReview, Requirement
    from vega.routers import runner_api

    async def fake_notify(_db, _group, content, *, reason, mention=None):
        return True

    monkeypatch.setattr(runner_api, "notify", fake_notify)
    req = Requirement(
        system_id=seeded["project"].id,
        code=f"TEST-S{seeded['person'].id}",
        title="结构化评审",
        claimant_id=seeded["person"].id,
        status="claimed",
    )
    db.add(req)
    await db.flush()
    review = PlanReview(requirement_id=req.id, status="running")
    db.add(review)
    await db.flush()
    task = SimpleNamespace(requirement_id=req.id, payload={"egm_review_id": review.id})
    blockers = [
        {"title": f"阻塞 {i}", "location": "章节", "problem": "问题", "why": "原因", "fix": "改法"}
        for i in range(4)
    ]
    await runner_api._finish_egm_review(
        db,
        task,
        SimpleNamespace(
            status="done",
            data={"status": "reviewed", "report_md": "", "findings": blockers},
            error=None,
        ),
    )
    assert review.status == "done"
    assert review.findings and len(review.findings) == 4
    assert review.blocker_count == 4


async def test_finish_review_explicit_pass_and_unparseable_incomplete(db, seeded, monkeypatch):
    from types import SimpleNamespace

    from vega.models import PlanReview, Requirement
    from vega.routers import runner_api

    sent: list[dict] = []

    async def fake_notify(_db, _group, content, *, reason, mention=None):
        sent.append({"content": content, "reason": reason})
        return True

    monkeypatch.setattr(runner_api, "notify", fake_notify)
    req = Requirement(
        system_id=seeded["project"].id,
        code=f"TEST-P{seeded['person'].id}",
        title="明确通过",
        claimant_id=seeded["person"].id,
        status="claimed",
    )
    db.add(req)
    await db.flush()

    # 结构化空 blockers = 通过
    pass_review = PlanReview(requirement_id=req.id, status="running")
    db.add(pass_review)
    await db.flush()
    task = SimpleNamespace(
        requirement_id=req.id, payload={"egm_review_id": pass_review.id, "review_mode": "light"}
    )
    await runner_api._finish_egm_review(
        db,
        task,
        SimpleNamespace(
            status="done",
            data={"status": "reviewed", "report_md": "", "findings": []},
            error=None,
        ),
    )
    assert pass_review.status == "done" and pass_review.blocker_count == 0
    assert not any(x["reason"] == "egm_review_blockers" for x in sent)

    # Markdown「无」= 通过
    md_review = PlanReview(requirement_id=req.id, status="running")
    db.add(md_review)
    await db.flush()
    task2 = SimpleNamespace(
        requirement_id=req.id, payload={"egm_review_id": md_review.id, "review_mode": "light"}
    )
    await runner_api._finish_egm_review(
        db,
        task2,
        SimpleNamespace(
            status="done",
            data={"status": "reviewed", "report_md": "## 阻塞项\n- 无\n\n## 建议\n- 无", "findings": None},
            error=None,
        ),
    )
    assert md_review.status == "done" and md_review.blocker_count == 0

    # 报告为空/损坏 => incomplete，不能当通过
    bad_review = PlanReview(requirement_id=req.id, status="running")
    db.add(bad_review)
    await db.flush()
    task3 = SimpleNamespace(
        requirement_id=req.id, payload={"egm_review_id": bad_review.id, "review_mode": "light"}
    )
    sent.clear()
    await runner_api._finish_egm_review(
        db,
        task3,
        SimpleNamespace(
            status="done",
            data={"status": "reviewed", "report_md": "# 报告\n无法识别的自由文本", "findings": None},
            error=None,
        ),
    )
    assert bad_review.status == "incomplete"
    assert "解析失败" in (bad_review.report_md or "")
    assert sent and sent[-1]["reason"] == "egm_review_incomplete"


def test_blocker_count_severity_is_case_insensitive():
    from vega.models import PlanReview

    r = PlanReview(requirement_id=1, status="done", findings=[{"severity": "blocker"}, {"severity": "Blocker"}, {"severity": "Major"}])
    assert r.blocker_count == 2


async def test_egm_review_clean_report_stays_done_with_none_findings(db, seeded, monkeypatch):
    """EGM 完整评审历史兼容：干净报告解析不到条目时仍 done，findings=None。"""
    from types import SimpleNamespace

    from vega.models import PlanReview, Requirement
    from vega.routers import runner_api

    async def fake_notify(_db, _group, content, *, reason, mention=None):
        return True

    monkeypatch.setattr(runner_api, "notify", fake_notify)
    req = Requirement(
        system_id=seeded["project"].id,
        code=f"TEST-EGM-C{seeded['person'].id}",
        title="EGM 干净报告",
        claimant_id=seeded["person"].id,
        status="claimed",
    )
    db.add(req)
    await db.flush()
    review = PlanReview(requirement_id=req.id, status="running")
    db.add(review)
    await db.flush()
    # 历史任务没有 review_mode：缺省按 egm 模式
    task = SimpleNamespace(requirement_id=req.id, payload={"egm_review_id": review.id})
    await runner_api._finish_egm_review(
        db,
        task,
        SimpleNamespace(
            status="done",
            data={"status": "reviewed", "report_md": "# 评审报告\n\n未发现需要阻塞开工的问题。", "findings": None},
            error=None,
        ),
    )
    assert review.status == "done"
    assert review.findings is None and review.blocker_count == 0

    # 空报告即便 data.status=reviewed 也不算通过
    empty_review = PlanReview(requirement_id=req.id, status="running")
    db.add(empty_review)
    await db.flush()
    task2 = SimpleNamespace(requirement_id=req.id, payload={"egm_review_id": empty_review.id})
    await runner_api._finish_egm_review(
        db,
        task2,
        SimpleNamespace(status="done", data={"status": "reviewed", "report_md": ""}, error=None),
    )
    assert empty_review.status == "incomplete"


async def test_egm_review_old_blockers_heading_counts_via_emoji(db, seeded, monkeypatch):
    """EGM 旧格式报告（🔴 Blockers 标题、无 Severity 标题）应按 emoji 计数而非 incomplete。"""
    from types import SimpleNamespace

    from vega.models import PlanReview, Requirement
    from vega.routers import runner_api

    sent: list[dict] = []

    async def fake_notify(_db, _group, content, *, reason, mention=None):
        sent.append({"content": content, "reason": reason})
        return True

    monkeypatch.setattr(runner_api, "notify", fake_notify)
    req = Requirement(
        system_id=seeded["project"].id,
        code=f"TEST-EGM-O{seeded['person'].id}",
        title="EGM 旧格式",
        claimant_id=seeded["person"].id,
        status="claimed",
    )
    db.add(req)
    await db.flush()
    review = PlanReview(requirement_id=req.id, status="running")
    db.add(review)
    await db.flush()
    task = SimpleNamespace(
        requirement_id=req.id, payload={"egm_review_id": review.id, "review_mode": "egm"}
    )
    report = "# EGM 评审报告\n\n## 2. 🔴 Blockers（3 项合并去重后）\n1. 接口契约缺少字段\n"
    await runner_api._finish_egm_review(
        db,
        task,
        SimpleNamespace(
            status="done",
            data={"status": "reviewed", "report_md": report, "findings": None},
            error=None,
        ),
    )
    assert review.status == "done"
    assert review.findings and len(review.findings) == 1
    assert review.blocker_count == 1
    assert sent and sent[-1]["reason"] == "egm_review_blockers"


async def test_review_with_blockers_notifies_and_counts(db, seeded, monkeypatch):
    from types import SimpleNamespace

    from vega.models import PlanReview, Requirement
    from vega.routers import runner_api

    sent: list[dict] = []

    async def fake_notify(_db, _group, content, *, reason, mention=None):
        sent.append({"content": content, "reason": reason, "mention": [p.id for p in mention or []]})
        return True

    monkeypatch.setattr(runner_api, "notify", fake_notify)

    req = Requirement(
        system_id=seeded["project"].id,
        code=f"TEST-B{seeded['person'].id}",
        title="阻塞项用例",
        claimant_id=seeded["person"].id,
        status="claimed",
    )
    db.add(req)
    await db.flush()
    review = PlanReview(requirement_id=req.id, status="running")
    db.add(review)
    await db.flush()
    task = SimpleNamespace(requirement_id=req.id, payload={"egm_review_id": review.id})
    report = "# 报告\n\n### 缺少回滚路径 - Severity: [Blocker]\n### 命名 - Severity: Major\n"

    await runner_api._finish_egm_review(
        db, task, SimpleNamespace(status="done", data={"status": "reviewed", "report_md": report}, error=None)
    )

    assert review.status == "done" and review.blocker_count == 1
    assert sent[-1]["reason"] == "egm_review_blockers"
    assert "1 个阻塞项" in sent[-1]["content"] and "缺少回滚路径" in sent[-1]["content"]
    assert seeded["person"].id in sent[-1]["mention"]


async def test_creating_project_can_bootstrap_egm(admin_client, db, seeded):
    from sqlalchemy import select

    from vega.models import RunnerTask

    r = await admin_client.post(
        "/api/systems",
        json={
            "group_id": seeded["group"].id,
            "gitlab_project_id": 99001,
            "path": "team/new-repo",
            "name": "new-repo",
            "code_prefix": "NEW",
            "run_egm_bootstrap": True,
        },
    )
    assert r.status_code == 200, r.text
    pid = r.json()["id"]

    await db.commit()
    tasks = (await db.scalars(select(RunnerTask).where(RunnerTask.type == "egm_job"))).all()
    task = next(t for t in tasks if t.payload.get("system_id") == pid)
    assert task.payload["kind"] == "bootstrap"
    task.status = "done"
    await db.commit()


async def test_project_egm_job_endpoint_enqueues_bootstrap(client, db, seeded):
    from sqlalchemy import select

    from vega.models import RunnerTask

    await _login(client, db, seeded)
    r = await client.post(f"/api/systems/{seeded['project'].id}/egm-jobs", json={"kind": "bootstrap"})
    assert r.status_code == 200, r.text
    rep = r.json()
    assert rep["kind"] == "bootstrap" and rep["status"] == "running"

    await db.commit()
    tasks = (await db.scalars(select(RunnerTask).where(RunnerTask.type == "egm_job"))).all()
    task = next(t for t in tasks if t.payload.get("egm_job_id") == rep["id"])
    assert task.payload["kind"] == "bootstrap" and task.payload["git_http_url"].endswith("/team/repo.git")

    # 同一项目允许并发 EGM 任务
    r = await client.post(f"/api/systems/{seeded['project'].id}/egm-jobs", json={"kind": "bootstrap"})
    assert r.status_code == 200, r.text

    for t in (await db.scalars(select(RunnerTask).where(RunnerTask.type == "egm_job"))).all():
        t.status = "done"
    await db.commit()


async def test_project_egm_job_uses_triggering_person_llm(client, db, seeded):
    """手动发起的项目级 EGM 用发起人自己的 LLM（p-url/p-api-key），不落到 AM 兜底模型。"""
    import json

    from sqlalchemy import select

    from vega.crypto import decrypt, encrypt
    from vega.models import RunnerTask

    await _login(client, db, seeded)
    person = seeded["person"]
    person.llm_base_url = "http://person.llm/v1"
    person.llm_model = "deepseek-v4.1-flash"
    person.llm_api_key_enc = encrypt(get_settings().secret_key, "sk-person")
    await db.commit()

    r = await client.post(f"/api/systems/{seeded['project'].id}/egm-jobs", json={"kind": "bootstrap"})
    assert r.status_code == 200, r.text
    rep = r.json()

    await db.commit()
    tasks = (await db.scalars(select(RunnerTask).where(RunnerTask.type == "egm_job"))).all()
    task = next(t for t in tasks if t.payload.get("egm_job_id") == rep["id"])
    env = json.loads(decrypt(get_settings().secret_key, task.secrets))["claude_env"]
    assert "p-url: http://person.llm/v1" in env["ANTHROPIC_CUSTOM_HEADERS"]
    assert "p-api-key: sk-person" in env["ANTHROPIC_CUSTOM_HEADERS"]
    assert env["ANTHROPIC_MODEL"] == "deepseek-v4.1-flash"
    task.status = "done"
    await db.commit()


async def test_adopting_a_plan_version_auto_enqueues_review(client, db, seeded, monkeypatch):
    from sqlalchemy import select

    from vega.models import PlanReview, RunnerTask

    await _login(client, db, seeded)
    req_id = await _claimed_req(client, seeded, "采用即评审")
    r = await client.post(f"/api/requirements/{req_id}/docs/from-ai", json={"content": "# 需求\n"})
    assert (await client.post(f"/api/requirements/{req_id}/docs/{r.json()['id']}/finalize")).status_code == 200
    monkeypatch.setattr(get_settings(), "egm_auto_review", True)

    async def adopt(text: str) -> dict:
        r = await client.post(f"/api/requirements/{req_id}/plan-versions", json={"content": text})
        assert r.status_code == 200, r.text
        await db.commit()  # 换一个 session 看见 API 的提交
        return r.json()

    async def reviews() -> list[PlanReview]:
        rows = await db.scalars(select(PlanReview).where(PlanReview.requirement_id == req_id))
        return list(rows)

    first = await adopt("# 方案A\n")
    rows = await reviews()
    assert len(rows) == 1 and rows[0].plan_version_id == first["id"]
    task = await db.scalar(
        select(RunnerTask).where(RunnerTask.requirement_id == req_id, RunnerTask.type == "egm_review")
    )
    assert task.payload["trigger"] == "auto" and task.payload["egm_review_id"] == rows[0].id

    # 同内容再点「采用」：复用同一版，不重复投
    assert (await adopt("# 方案A\n"))["created"] is False
    assert len(await reviews()) == 1

    # 上一轮还在跑：新版本仍自动投递评审（允许并发）
    await adopt("# 方案B\n")
    assert len(await reviews()) == 2

    # 再采用新版本：继续投递
    rows[0].status = "done"
    await db.commit()
    await adopt("# 方案C\n")
    assert len(await reviews()) == 3

    for t in (await db.scalars(select(RunnerTask).where(RunnerTask.requirement_id == req_id))).all():
        t.status = "done"
    await db.commit()


async def test_incomplete_or_failed_review_notifies_claimant(db, seeded, monkeypatch):
    from types import SimpleNamespace

    from vega.models import PlanReview, Requirement
    from vega.routers import runner_api

    sent: list[dict] = []

    async def fake_notify(_db, group, content, *, reason, mention=None):
        sent.append({"group": group.id, "content": content, "reason": reason, "mention": [p.id for p in mention or []]})
        return True

    monkeypatch.setattr(runner_api, "notify", fake_notify)

    req = Requirement(
        system_id=seeded["project"].id,
        code=f"TEST-N{seeded['person'].id}",
        title="通知用例",
        claimant_id=seeded["person"].id,
        status="claimed",
    )
    db.add(req)
    await db.flush()
    review = PlanReview(requirement_id=req.id, status="running")
    db.add(review)
    await db.flush()
    task = SimpleNamespace(requirement_id=req.id, payload={"egm_review_id": review.id})

    await runner_api._finish_egm_review(
        db, task, SimpleNamespace(status="done", data={"status": "incomplete", "report_md": "没读到评审标准"}, error=None)
    )
    assert review.status == "incomplete"
    assert sent[-1]["reason"] == "egm_review_incomplete"
    assert "通知用例" in sent[-1]["content"] and seeded["person"].id in sent[-1]["mention"]

    review.status = "running"
    await runner_api._finish_egm_review(db, task, SimpleNamespace(status="failed", data={}, error="boom"))
    assert sent[-1]["reason"] == "egm_review_failed"
    assert "boom" in sent[-1]["content"]


async def test_egm_reports_delete_single_and_clear(client, admin_client, db, seeded):
    from vega.models import EgmReport, System

    await _login(client, db, seeded)
    pid = seeded["project"].id
    done = EgmReport(system_id=pid, kind="bootstrap", status="done", report_md="# ok")
    failed = EgmReport(system_id=pid, kind="drift", status="failed", report_md="boom")
    running = EgmReport(system_id=pid, kind="drift", status="running")
    db.add_all([done, failed, running])
    await db.commit()

    # 执行中的报告不能删；有执行中的也不能清空
    r = await client.delete(f"/api/systems/{pid}/egm-reports/{running.id}")
    assert r.status_code == 409
    r = await client.delete(f"/api/systems/{pid}/egm-reports")
    assert r.status_code == 409

    r = await client.delete(f"/api/systems/{pid}/egm-reports/{failed.id}")
    assert r.status_code == 200, r.text
    ids = [x["id"] for x in (await client.get(f"/api/systems/{pid}/egm-reports")).json()]
    assert failed.id not in ids and done.id in ids

    # 已删过 / 不存在
    r = await client.delete(f"/api/systems/{pid}/egm-reports/{failed.id}")
    assert r.status_code == 404

    # 报告不属于该系统：即便管理员也不许跨系统删
    other = System(
        group_id=seeded["group"].id,
        gitlab_project_id=pid + 90000,
        path="team/other",
        name="other",
        code_prefix="OTH",
    )
    db.add(other)
    await db.commit()
    r = await admin_client.delete(f"/api/systems/{other.id}/egm-reports/{done.id}")
    assert r.status_code == 404

    # 执行结束后可整体清空
    running.status = "done"
    await db.commit()
    r = await client.delete(f"/api/systems/{pid}/egm-reports")
    assert r.status_code == 200, r.text
    assert r.json()["deleted"] == 2
    assert (await client.get(f"/api/systems/{pid}/egm-reports")).json() == []


async def test_egm_reports_delete_requires_owner(client, db, seeded):
    from conftest import login_as
    from vega.models import EgmReport

    await _login(client, db, seeded)
    pid = seeded["project"].id
    rep = EgmReport(system_id=pid, kind="bootstrap", status="done")
    db.add(rep)
    await db.commit()

    token, _ = await login_as(client, db, f"outsider{seeded['person'].id}")
    client.headers["Authorization"] = f"Bearer {token}"
    r = await client.delete(f"/api/systems/{pid}/egm-reports/{rep.id}")
    assert r.status_code == 403
    r = await client.delete(f"/api/systems/{pid}/egm-reports")
    assert r.status_code == 403


async def test_egm_drift_sweep_skips_projects_checked_this_week(db, seeded, monkeypatch):
    from vega.models import EgmReport, Requirement
    from vega.routers import systems as systems_mod

    monkeypatch.setattr(get_settings(), "egm_auto_drift", True)
    db.add(
        Requirement(
            system_id=seeded["project"].id,
            code=f"TEST-D{seeded['person'].id}",
            title="漂移用例",
            plan_md="# 方案",
        )
    )
    await db.commit()

    queued: list[tuple[int, str]] = []

    async def fake_enqueue(_db, project, kind):
        queued.append((project.id, kind))
        return EgmReport(system_id=project.id, kind=kind, status="running")

    monkeypatch.setattr(systems_mod, "enqueue_project_egm_job", fake_enqueue)

    assert await systems_mod.egm_drift_sweep(db) >= 1
    assert (seeded["project"].id, "drift") in queued

    # 7 天内已经跑过 drift：这周不再投
    queued.clear()
    db.add(EgmReport(system_id=seeded["project"].id, kind="drift", status="done"))
    await db.commit()
    await systems_mod.egm_drift_sweep(db)
    assert (seeded["project"].id, "drift") not in queued
