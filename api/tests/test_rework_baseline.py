"""F4 返工接续上一轮 MR 分支 + F6 方案评审固定基线。"""

from __future__ import annotations

import asyncio
import subprocess
import time
import uuid
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from vega import bug_feedback as bug_feedback_mod
from vega import runner as runner_mod
from vega.bug_feedback import previous_mr_baseline, task_base_branch
from vega.gitlab import GitlabClient
from vega.models import (
    DevTask,
    PlanReview,
    PlanVersion,
    Requirement,
    RunnerTask,
)
from vega.routers import requirements as requirements_mod
from vega.routers.requirements import _enqueue_plan_review, _repo_payloads
from vega.routers.runner_api import _finish_dev_task
from vega.routers.tasks import enqueue_dev_task
from vega.runner import EGM_REVIEW_RULES, LIGHT_REVIEW_PROMPT, Runner
from vega.schemas import TaskResultIn

SHA1 = "a" * 40
SHA2 = "b" * 40
SHA3 = "c" * 40


def _code(prefix: str = "REQ-RB") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


@pytest.fixture(autouse=True)
async def _cleanup(db):
    yield
    reqs = (
        await db.scalars(select(Requirement).where(Requirement.code.like("REQ-RB-%")))
    ).all()
    for r in reqs:
        for t in (
            await db.scalars(select(RunnerTask).where(RunnerTask.requirement_id == r.id))
        ).all():
            await db.delete(t)
        for pr in (
            await db.scalars(select(PlanReview).where(PlanReview.requirement_id == r.id))
        ).all():
            await db.delete(pr)
        for pv in (
            await db.scalars(select(PlanVersion).where(PlanVersion.requirement_id == r.id))
        ).all():
            await db.delete(pv)
        for dt in (
            await db.scalars(select(DevTask).where(DevTask.requirement_id == r.id))
        ).all():
            await db.delete(dt)
        await db.delete(r)
    await db.commit()


async def _seed_req_task(
    db, seeded, *, mr_iid: int | None = None, branch: str | None = None, rework_round: int = 0
):
    project = seeded["project"]
    req = Requirement(
        system_id=project.id,
        code=_code(),
        title="返工基线",
        status="confirmed",
        claimant_id=seeded["person"].id,
        rework_round=rework_round,
    )
    db.add(req)
    await db.flush()
    dev = DevTask(
        requirement_id=req.id,
        system_id=project.id,
        code=f"TASK-{req.code}-1",
        status="mr_created" if mr_iid else "pending",
        creator_id=seeded["person"].id,
        mr_iid=mr_iid,
        branch=branch,
    )
    db.add(dev)
    await db.flush()
    return req, dev


# ---------- F4: previous_mr_baseline 与返工派发 ----------


async def test_previous_mr_baseline_opened_and_enqueue_continuation(db, seeded, monkeypatch):
    project = seeded["project"]
    req, old = await _seed_req_task(
        db, seeded, mr_iid=81, branch="feature/test/zhangsan/REQ-RB-old/t1", rework_round=1
    )

    async def fake_detail(self, client, project_id, mr_iid):
        assert mr_iid == 81
        return {"state": "opened", "source_branch": "feature/test/zhangsan/old/t1", "sha": SHA1}

    monkeypatch.setattr(GitlabClient, "mr_detail", fake_detail)

    base = await previous_mr_baseline(db, req, project, seeded["group"])
    assert base == {
        "mr_iid": 81,
        "base_branch": "feature/test/zhangsan/old/t1",
        "base_sha": SHA1,
        "task_id": old.id,
    }

    task = DevTask(
        requirement_id=req.id,
        system_id=project.id,
        code=f"TASK-{req.code}-2",
        status="pending",
        creator_id=seeded["person"].id,
    )
    db.add(task)
    await db.flush()
    # 上一轮 source 分支与 MR 目标不同（nightly）不应被判分支配置错误
    branch, err = await enqueue_dev_task(db, task, req, project, seeded["group"])
    assert err is None and branch

    rt = await db.scalar(
        select(RunnerTask)
        .where(RunnerTask.dev_task_id == task.id, RunnerTask.type == "dev_task")
        .order_by(RunnerTask.id.desc())
    )
    assert rt is not None
    assert rt.payload["base_branch"] == "feature/test/zhangsan/old/t1"
    assert rt.payload["base_sha"] == SHA1
    assert task.snapshot["base_branch"] == "feature/test/zhangsan/old/t1"
    assert task.snapshot["base_sha"] == SHA1
    assert task.snapshot["continued_from_mr"] == 81
    assert task.snapshot["parent_task_id"] == old.id

    prompt = rt.payload["prompt"]
    assert "feature/test/zhangsan/old/t1" in prompt and SHA1 in prompt and "MR !81" in prompt
    assert "本轮必须基于该基线增量修改" in prompt
    assert "不要重做上一轮已落地内容" in prompt
    assert "只改本次评审问题涉及范围" in prompt


async def test_previous_mr_baseline_merged_uses_target_head(db, seeded, monkeypatch):
    project = seeded["project"]
    project.mr_target_branch = "prod"
    await db.flush()
    req, old = await _seed_req_task(db, seeded, mr_iid=82, rework_round=1)

    async def fake_detail(self, client, project_id, mr_iid):
        return {"state": "merged", "source_branch": "feature/old/t1", "sha": SHA1}

    calls: list[str] = []

    async def fake_head(self, client, project_id, ref):
        calls.append(ref)
        return SHA2

    monkeypatch.setattr(GitlabClient, "mr_detail", fake_detail)
    monkeypatch.setattr(GitlabClient, "branch_head_sha", fake_head)

    base = await previous_mr_baseline(db, req, project, seeded["group"])
    assert calls == ["prod"]
    assert base["base_branch"] == "prod"
    assert base["base_sha"] == SHA2
    assert base["merged_mr_iid"] == 82
    assert base["task_id"] == old.id

    task = DevTask(
        requirement_id=req.id,
        system_id=project.id,
        code=f"TASK-{req.code}-2",
        status="pending",
        creator_id=seeded["person"].id,
    )
    db.add(task)
    await db.flush()
    branch, err = await enqueue_dev_task(db, task, req, project, seeded["group"])
    assert err is None and branch
    rt = await db.scalar(
        select(RunnerTask)
        .where(RunnerTask.dev_task_id == task.id, RunnerTask.type == "dev_task")
        .order_by(RunnerTask.id.desc())
    )
    assert rt.payload["base_branch"] == "prod" and rt.payload["base_sha"] == SHA2
    assert task.snapshot["continued_from_mr"] == 82


async def test_previous_mr_baseline_closed_error_and_no_history_fallback(db, seeded, monkeypatch):
    project = seeded["project"]
    req, old = await _seed_req_task(db, seeded, mr_iid=83)

    # closed → 忽略，回落 task_base_branch
    async def fake_closed(self, client, project_id, mr_iid):
        return {"state": "closed", "source_branch": "feature/closed", "sha": SHA1}

    monkeypatch.setattr(GitlabClient, "mr_detail", fake_closed)
    assert await previous_mr_baseline(db, req, project, seeded["group"]) is None

    # GitLab 异常 → 记录日志并回落，不阻塞派发
    async def fake_boom(self, client, project_id, mr_iid):
        raise httpx.ConnectError("gitlab down")

    monkeypatch.setattr(GitlabClient, "mr_detail", fake_boom)
    assert await previous_mr_baseline(db, req, project, seeded["group"]) is None

    task = DevTask(
        requirement_id=req.id,
        system_id=project.id,
        code=f"TASK-{req.code}-2",
        status="pending",
        creator_id=seeded["person"].id,
    )
    db.add(task)
    await db.flush()
    branch, err = await enqueue_dev_task(db, task, req, project, seeded["group"])
    assert err is None and branch
    rt = await db.scalar(
        select(RunnerTask)
        .where(RunnerTask.dev_task_id == task.id, RunnerTask.type == "dev_task")
        .order_by(RunnerTask.id.desc())
    )
    assert rt.payload["base_branch"] == task_base_branch(req, project)
    assert rt.payload["base_sha"] is None
    assert task.snapshot["continued_from_mr"] is None
    assert "本轮为返工" not in rt.payload["prompt"]

    # 无历史 MR：首轮回落 task_base_branch
    req2 = Requirement(
        system_id=project.id,
        code=_code(),
        title="首轮",
        status="confirmed",
        claimant_id=seeded["person"].id,
    )
    db.add(req2)
    await db.flush()
    task2 = DevTask(
        requirement_id=req2.id,
        system_id=project.id,
        code=f"TASK-{req2.code}-1",
        status="pending",
        creator_id=seeded["person"].id,
    )
    db.add(task2)
    await db.flush()
    branch2, err2 = await enqueue_dev_task(db, task2, req2, project, seeded["group"])
    assert err2 is None and branch2
    rt2 = await db.scalar(
        select(RunnerTask)
        .where(RunnerTask.dev_task_id == task2.id, RunnerTask.type == "dev_task")
        .order_by(RunnerTask.id.desc())
    )
    assert rt2.payload["base_branch"] == task_base_branch(req2, project)
    assert rt2.payload["base_sha"] is None
    assert rt2.payload["prompt"].count("本轮为返工") == 0
    assert old.id  # 保持引用


async def test_dispatch_plan_version_passes_previous_mr_baseline(db, seeded, monkeypatch):
    from vega.routers.requirements import dispatch_plan_version

    project = seeded["project"]
    req, old = await _seed_req_task(db, seeded, mr_iid=84, rework_round=1)
    version = PlanVersion(requirement_id=req.id, version=2, content="# 修订方案\n")
    db.add(version)
    await db.flush()

    async def fake_detail(self, client, project_id, mr_iid):
        return {"state": "opened", "source_branch": "feature/rw/t1", "sha": SHA3}

    monkeypatch.setattr(GitlabClient, "mr_detail", fake_detail)

    tasks = await dispatch_plan_version(db, req, version)
    assert len(tasks) == 1
    task = tasks[0]
    rt = await db.scalar(
        select(RunnerTask)
        .where(RunnerTask.dev_task_id == task.id, RunnerTask.type == "dev_task")
        .order_by(RunnerTask.id.desc())
    )
    assert rt.payload["base_branch"] == "feature/rw/t1"
    assert rt.payload["base_sha"] == SHA3
    assert task.snapshot["parent_task_id"] == old.id
    assert task.snapshot["continued_from_mr"] == 84


# ---------- F4: runner preflight ----------


def _rev(cwd: Path, ref: str) -> str:
    return subprocess.run(
        ["git", "rev-parse", ref], cwd=str(cwd), capture_output=True, text=True, check=True
    ).stdout.strip()


def _seed_two_branch_repo(root: Path) -> tuple[Path, str, str]:
    seed = root / "seed"
    seed.mkdir(parents=True)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q", "-b", "master", str(seed)], check=True)
    (seed / "README.md").write_text("# repo\n", encoding="utf-8")
    subprocess.run([*git, "add", "-A"], cwd=seed, check=True)
    subprocess.run([*git, "commit", "-qm", "init"], cwd=seed, check=True)
    master = _rev(seed, "HEAD")
    subprocess.run([*git, "checkout", "-qb", "feature/old"], cwd=seed, check=True)
    (seed / "old.txt").write_text("old rework\n", encoding="utf-8")
    subprocess.run([*git, "add", "-A"], cwd=seed, check=True)
    subprocess.run([*git, "commit", "-qm", "old feature"], cwd=seed, check=True)
    feat = _rev(seed, "HEAD")
    bare = root / "repo.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(bare)], check=True)
    return bare, master, feat


def _patch_runner_side_effects(monkeypatch):
    async def noop_emit(*_a, **_k):
        return None

    async def noop_result(*_a, **_k):
        return None

    async def noop_prepare(*_a, **_k):
        return None

    async def noop_crg_ready(*_a, **_k):
        return True

    monkeypatch.setattr(Runner, "_crg_sync_bg", lambda self, repo: None)
    monkeypatch.setattr(Runner, "_daemon_register", lambda self, repo: None)
    monkeypatch.setattr(Runner, "_prepare_dev_workspace", noop_prepare)
    monkeypatch.setattr(Runner, "_crg_ready", noop_crg_ready)
    monkeypatch.setattr(Runner, "_emit", noop_emit)
    monkeypatch.setattr(Runner, "_result", noop_result)


async def test_exec_dev_task_checks_out_base_sha(tmp_path, monkeypatch):
    bare, _master, feat = _seed_two_branch_repo(tmp_path)
    _patch_runner_side_effects(monkeypatch)
    seen: dict = {}

    async def fake_claude(args, env, *, cwd=None, prompt=None, partial=False):
        seen["head"] = _rev(Path(cwd), "HEAD")
        Path(cwd, "FEATURE.txt").write_text("rework\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=cwd, check=True)
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "rework"],
            cwd=cwd,
            check=True,
        )
        yield {"kind": "result", "text": "done"}

    monkeypatch.setattr(runner_mod, "run_claude", fake_claude)

    runner = Runner(workdir=tmp_path / "home")
    branch = "feature/test/new/t2"
    payload = {
        "dev_task_id": 3201,
        "requirement_id": 1,
        "prompt": "实现返工",
        "docs": [],
        "session_id": "s-base-sha",
        "git_http_url": f"file://{bare}",
        "git_token": "",
        "default_branch": "master",
        "base_branch": "feature/old",
        "base_sha": feat,
        "branch": branch,
        "claude_env": {},
        "expect_change": True,
    }
    await runner._exec_dev_task(1, payload)
    assert seen["head"] == feat
    parents = subprocess.run(
        ["git", "--git-dir", str(bare), "rev-list", "--parents", "-n", "1", branch],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert parents[1] == feat


async def test_exec_dev_task_preflight_mismatch_fails_before_claude(tmp_path, monkeypatch):
    bare, _master, feat = _seed_two_branch_repo(tmp_path)
    _patch_runner_side_effects(monkeypatch)
    called = {"claude": False}

    async def fake_claude(args, env, *, cwd=None, prompt=None, partial=False):
        called["claude"] = True
        yield {"kind": "result", "text": "should not run"}

    monkeypatch.setattr(runner_mod, "run_claude", fake_claude)

    orig_git = runner_mod._git

    def fake_git(*args, **kwargs):
        if args[:2] == ("rev-parse", "HEAD") and kwargs.get("cwd"):
            return "0" * 40
        return orig_git(*args, **kwargs)

    monkeypatch.setattr(runner_mod, "_git", fake_git)

    runner = Runner(workdir=tmp_path / "home")
    payload = {
        "dev_task_id": 3202,
        "requirement_id": 1,
        "prompt": "实现返工",
        "docs": [],
        "session_id": "s-preflight-bad",
        "git_http_url": f"file://{bare}",
        "git_token": "",
        "default_branch": "master",
        "base_branch": "feature/old",
        "base_sha": feat,
        "branch": "feature/test/new/t2-bad",
        "claude_env": {},
        "expect_change": True,
    }
    with pytest.raises(RuntimeError, match="preflight") as excinfo:
        await runner._exec_dev_task(1, payload)
    assert called["claude"] is False
    assert feat in str(excinfo.value) and "0" * 40 in str(excinfo.value)


async def test_exec_dev_task_missing_base_sha_fails_before_claude(tmp_path, monkeypatch):
    bare, _master, _feat = _seed_two_branch_repo(tmp_path)
    _patch_runner_side_effects(monkeypatch)
    called = {"claude": False}

    async def fake_claude(args, env, *, cwd=None, prompt=None, partial=False):
        called["claude"] = True
        yield {"kind": "result", "text": "should not run"}

    monkeypatch.setattr(runner_mod, "run_claude", fake_claude)
    runner = Runner(workdir=tmp_path / "home")
    payload = {
        "dev_task_id": 3203,
        "requirement_id": 1,
        "prompt": "实现返工",
        "docs": [],
        "session_id": "s-base-sha-missing",
        "git_http_url": f"file://{bare}",
        "git_token": "",
        "default_branch": "master",
        "base_branch": "feature/old",
        "base_sha": "1" * 40,
        "branch": "feature/test/new/t2-missing",
        "claude_env": {},
        "expect_change": True,
    }
    with pytest.raises(RuntimeError, match="base_sha"):
        await runner._exec_dev_task(1, payload)
    assert called["claude"] is False


# ---------- F4: 新 MR 成功后关闭旧 open MR ----------


async def _seed_finish_ctx(db, seeded, *, old_mr_iid: int = 80, rework_round: int = 1):
    project = seeded["project"]
    req = Requirement(
        system_id=project.id,
        code=_code(),
        title="新 MR 取代旧 MR",
        status="confirmed",
        claimant_id=seeded["person"].id,
        rework_round=rework_round,
    )
    db.add(req)
    await db.flush()
    old = DevTask(
        requirement_id=req.id,
        system_id=project.id,
        code=f"TASK-{req.code}-1",
        status="mr_created",
        creator_id=seeded["person"].id,
        mr_iid=old_mr_iid,
        branch="feature/old/t1",
    )
    dev = DevTask(
        requirement_id=req.id,
        system_id=project.id,
        code=f"TASK-{req.code}-2",
        status="running",
        creator_id=seeded["person"].id,
        branch=f"feature/new/{req.code}/t2",
    )
    db.add_all([old, dev])
    await db.flush()
    rt = RunnerTask(
        type="dev_task",
        payload={},
        requirement_id=req.id,
        dev_task_id=dev.id,
        status="claimed",
    )
    db.add(rt)
    await db.commit()
    return req, old, dev, rt


async def _patch_finish_gl(monkeypatch, *, old_state: str, create_fails: bool = False):
    calls: dict = {"closed": [], "notes": [], "create": 0}

    async def fake_branch_exists(self, client, project_id, branch):
        return True

    async def fake_compare(self, client, project_id, from_ref, to_ref):
        return {"commits": [{"id": "x"}], "diffs": [{"new_path": "api/x.py"}]}

    async def fake_create(self, client, project_id, **kwargs):
        calls["create"] += 1
        if create_fails:
            raise RuntimeError("create boom")
        return {"iid": 81, "web_url": "http://gitlab.test/mr/81"}

    async def fake_detail(self, client, project_id, mr_iid):
        return {"iid": mr_iid, "state": old_state}

    async def fake_close(self, client, project_id, mr_iid):
        calls["closed"].append(mr_iid)
        return {"iid": mr_iid, "state": "closed"}

    async def fake_note(self, client, project_id, mr_iid, body):
        calls["notes"].append((mr_iid, body))
        return {}

    monkeypatch.setattr(GitlabClient, "branch_exists", fake_branch_exists)
    monkeypatch.setattr(GitlabClient, "compare_refs", fake_compare)
    monkeypatch.setattr(GitlabClient, "create_mr", fake_create)
    monkeypatch.setattr(GitlabClient, "mr_detail", fake_detail)
    monkeypatch.setattr(GitlabClient, "close_mr", fake_close)
    monkeypatch.setattr(GitlabClient, "add_mr_note", fake_note)
    return calls


async def test_finish_dev_task_closes_old_open_mr_and_notes(db, seeded, monkeypatch):
    req, old, dev, rt = await _seed_finish_ctx(db, seeded, old_mr_iid=80, rework_round=1)
    calls = await _patch_finish_gl(monkeypatch, old_state="opened")

    await _finish_dev_task(
        db, rt, TaskResultIn(status="done", data={"status": "pushed", "branch": dev.branch})
    )
    await db.commit()
    await db.refresh(dev)
    await db.refresh(old)

    assert dev.status == "mr_created" and dev.mr_iid == 81
    assert calls["closed"] == [80]
    assert len(calls["notes"]) == 1
    mr_iid, note = calls["notes"][0]
    assert mr_iid == 80
    assert "已被返工新 MR !81 取代（第 1 轮）" in note
    assert "superseded by !81" in note
    assert old.error == "已被 MR !81 取代（返工）"
    assert old.status == "mr_created"  # 不改 status 枚举


async def test_finish_dev_task_does_not_close_merged_mr(db, seeded, monkeypatch):
    _req, old, dev, rt = await _seed_finish_ctx(db, seeded, old_mr_iid=80)
    calls = await _patch_finish_gl(monkeypatch, old_state="merged")

    await _finish_dev_task(
        db, rt, TaskResultIn(status="done", data={"status": "pushed", "branch": dev.branch})
    )
    await db.commit()
    await db.refresh(dev)
    await db.refresh(old)

    assert dev.status == "mr_created" and dev.mr_iid == 81
    assert calls["closed"] == []
    assert calls["notes"] == []
    assert old.error is None


async def test_finish_dev_task_create_failure_does_not_close_old_mr(db, seeded, monkeypatch):
    sent: list[dict] = []

    async def fake_notify(db, group, content, *, reason, mention=None):
        sent.append({"reason": reason, "content": content})
        return True

    monkeypatch.setattr("vega.routers.runner_api.notify", fake_notify)
    _req, old, dev, rt = await _seed_finish_ctx(db, seeded, old_mr_iid=80)
    calls = await _patch_finish_gl(monkeypatch, old_state="opened", create_fails=True)

    await _finish_dev_task(
        db, rt, TaskResultIn(status="done", data={"status": "pushed", "branch": dev.branch})
    )
    await db.commit()
    await db.refresh(dev)
    await db.refresh(old)

    assert dev.status == "failed" and "MR 创建失败" in dev.error
    assert calls["create"] == 1
    assert calls["closed"] == []
    assert calls["notes"] == []
    assert old.error is None
    assert sent and sent[0]["reason"] == "mr_failed"


# ---------- F6: 方案评审固定基线 ----------


async def test_enqueue_plan_review_payload_has_baseline_and_previous_mr(db, seeded, monkeypatch):
    project = seeded["project"]
    req, old = await _seed_req_task(db, seeded, mr_iid=90, rework_round=1)
    version = PlanVersion(requirement_id=req.id, version=1, content="# 修订方案\n")
    db.add(version)
    await db.flush()

    async def fake_detail(self, client, project_id, mr_iid):
        assert mr_iid == 90
        return {"state": "opened", "source_branch": "feature/rw/t1", "sha": SHA1}

    async def fake_changes(self, client, project_id, mr_iid):
        return [
            {"new_path": "a.py"},
            {"new_path": "b.py"},
            {"old_path": "c.py"},
        ]

    monkeypatch.setattr(GitlabClient, "mr_detail", fake_detail)
    monkeypatch.setattr(GitlabClient, "mr_changes", fake_changes)

    review = await _enqueue_plan_review(db, req, version, trigger="manual", mode="light")
    await db.commit()
    rt = await db.get(RunnerTask, review.runner_task_id)
    assert rt is not None and rt.type == "egm_review"
    # 没定稿文档时 docs 为空列表（老节奏/兼容），runner 不下载任何文档
    assert rt.payload["docs"] == []
    repos = rt.payload["repos"]
    assert len(repos) == 1
    repo = repos[0]
    assert repo["base_ref"] == "feature/rw/t1"
    assert repo["base_sha"] == SHA1
    pm = repo["previous_mr"]
    assert pm["mr_iid"] == 90
    assert pm["branch"] == "feature/rw/t1"
    assert pm["sha"] == SHA1
    assert pm["changed_files"] == ["a.py", "b.py", "c.py"]

    # 无历史 MR：base_ref 回退 task_base_branch，base_sha 取 GitLab branch_head_sha
    req2 = Requirement(
        system_id=project.id,
        code=_code(),
        title="首轮评审",
        status="confirmed",
        claimant_id=seeded["person"].id,
    )
    db.add(req2)
    await db.flush()
    refs: list[str] = []

    async def fake_head(self, client, project_id, ref):
        refs.append(ref)
        return SHA2

    monkeypatch.setattr(GitlabClient, "branch_head_sha", fake_head)
    payloads = await _repo_payloads(db, req2, seeded["group"])
    assert refs == [task_base_branch(req2, project)]
    assert payloads[0]["base_ref"] == task_base_branch(req2, project)
    assert payloads[0]["base_sha"] == SHA2
    assert "previous_mr" not in payloads[0]
    assert old.id


async def test_exec_egm_review_checks_out_base_sha_and_prompt_baseline(tmp_path, monkeypatch):
    bare, _master, feat = _seed_two_branch_repo(tmp_path)
    _patch_runner_side_effects(monkeypatch)
    seen: dict = {}

    async def fake_claude(args, env, *, cwd=None, prompt=None, partial=False):
        seen["cwd"] = cwd
        seen["prompt"] = prompt
        seen["head"] = _rev(Path(cwd), "HEAD")
        yield {"kind": "result", "text": ""}

    monkeypatch.setattr(runner_mod, "run_claude", fake_claude)

    runner = Runner(workdir=tmp_path / "home")
    results: list[tuple] = []

    async def fake_result(task_id, status, error=None, data=None):
        results.append((status, error, data))

    monkeypatch.setattr(runner, "_result", fake_result)
    payload = {
        "requirement_id": 9600,
        "egm_review_id": 1,
        "design_md": "# 方案\n",
        "review_mode": "light",
        "claude_env": {},
        "git_http_url": f"file://{bare}",
        "git_token": "",
        "default_branch": "master",
        "repos": [
            {
                "system_id": 1,
                "name": "repo",
                "path": "team/repo",
                "role": "primary",
                "git_http_url": f"file://{bare}",
                "default_branch": "master",
                "base_ref": "feature/old",
                "base_sha": feat,
                "previous_mr": {
                    "mr_iid": 90,
                    "branch": "feature/old",
                    "sha": feat,
                    "changed_files": ["a.py", "b.py"],
                },
            }
        ],
    }
    art = runner._egm_dir(payload, "review-7")

    async def on_run():
        (art / "consolidated_review_report.md").write_text(
            "# 评审结论\n\n## 阻塞项\n- 无\n", encoding="utf-8"
        )
        (art / "findings.json").write_text(
            '{"verdict":"pass","blockers":[],"suggestions":[]}', encoding="utf-8"
        )

    orig_claude = fake_claude

    async def fake_claude_with_report(args, env, *, cwd=None, prompt=None, partial=False):
        await on_run()
        async for evt in orig_claude(args, env, cwd=cwd, prompt=prompt, partial=partial):
            yield evt

    monkeypatch.setattr(runner_mod, "run_claude", fake_claude_with_report)

    await runner._exec_egm_review(7, payload)

    assert seen["head"] == feat
    prompt = seen["prompt"]
    assert f"team/repo@{feat}" in prompt
    assert "a.py" in prompt and "b.py" in prompt
    assert "不要按默认分支 HEAD 判断" in prompt
    assert "判断设计声称「已落地/保留」时按该基线核对" in prompt
    assert "上一轮 MR 已包含改动文件清单" in prompt

    status, _error, data = results[0]
    assert status == "done" and data["status"] == "reviewed"
    assert data["report_md"].startswith(f"评审基线：team/repo@{feat}\n\n")
    assert "# 评审结论" in data["report_md"]
    assert not (tmp_path / "home" / "worktrees" / "egm-review-1-7").exists()


def test_review_and_plan_prompts_require_baseline_evidence():
    assert "{baseline}" in LIGHT_REVIEW_PROMPT
    assert "{baseline}" in EGM_REVIEW_RULES
    egm = EGM_REVIEW_RULES.format(target="t", repo="r", art="a", baseline="BASELINE-X")
    assert "BASELINE-X" in egm

    from vega.claude import plan_args
    from vega.rework import _prompt

    args = plan_args("sid", False)
    sys_prompt = args[args.index("--append-system-prompt") + 1]
    assert "声称已落地/保留的改动必须指出所在分支/commit 或文件证据；不得假设" in sys_prompt
    req = Requirement(
        system_id=1, code="REQ-RB-P", title="提示词约束", status="claimed", rework_round=1
    )
    assert "声称已落地/保留的改动必须指出所在分支/commit 或文件证据；不得假设" in _prompt(
        req, "发现"
    )


# ---------- GitLab 查询短超时兜底 ----------


async def test_previous_mr_baseline_timeout_falls_back(db, seeded, monkeypatch, caplog):
    project = seeded["project"]
    req, _old = await _seed_req_task(db, seeded, mr_iid=85)

    async def slow_detail(self, client, project_id, mr_iid):
        await asyncio.sleep(5)
        return {"state": "opened", "source_branch": "feature/slow", "sha": SHA1}

    monkeypatch.setattr(GitlabClient, "mr_detail", slow_detail)
    monkeypatch.setattr(bug_feedback_mod, "GITLAB_BASELINE_TIMEOUT_S", 0.05)

    started = time.monotonic()
    result = await previous_mr_baseline(db, req, project, seeded["group"])
    elapsed = time.monotonic() - started
    assert result is None
    assert elapsed < 1.0
    assert any("超时" in r.message for r in caplog.records)


async def test_repo_payloads_branch_head_sha_timeout_degrades(db, seeded, monkeypatch):
    project = seeded["project"]
    req = Requirement(
        system_id=project.id,
        code=_code(),
        title="分支 head 超时",
        status="confirmed",
        claimant_id=seeded["person"].id,
    )
    db.add(req)
    await db.flush()

    async def slow_head(self, client, project_id, ref):
        await asyncio.sleep(5)
        return SHA1

    monkeypatch.setattr(GitlabClient, "branch_head_sha", slow_head)
    monkeypatch.setattr(requirements_mod, "GITLAB_REPO_QUERY_TIMEOUT_S", 0.05)
    monkeypatch.setattr(requirements_mod, "REPO_BASELINE_BUDGET_S", 0.2)

    started = time.monotonic()
    payloads = await _repo_payloads(db, req, seeded["group"])
    assert time.monotonic() - started < 1.0
    assert payloads[0]["base_ref"] == task_base_branch(req, project)
    assert payloads[0]["base_sha"] is None


async def test_repo_payloads_mr_changes_timeout_degrades(db, seeded, monkeypatch):
    project = seeded["project"]
    req, _old = await _seed_req_task(db, seeded, mr_iid=86)

    async def fake_detail(self, client, project_id, mr_iid):
        return {"state": "opened", "source_branch": "feature/slow-changes", "sha": SHA1}

    async def slow_changes(self, client, project_id, mr_iid):
        await asyncio.sleep(5)
        return [{"new_path": "never.py"}]

    monkeypatch.setattr(GitlabClient, "mr_detail", fake_detail)
    monkeypatch.setattr(GitlabClient, "mr_changes", slow_changes)
    monkeypatch.setattr(requirements_mod, "GITLAB_REPO_QUERY_TIMEOUT_S", 0.05)
    monkeypatch.setattr(requirements_mod, "REPO_BASELINE_BUDGET_S", 0.2)

    started = time.monotonic()
    payloads = await _repo_payloads(db, req, seeded["group"])
    assert time.monotonic() - started < 1.0
    pm = payloads[0]["previous_mr"]
    assert pm["mr_iid"] == 86
    assert pm["changed_files"] == []
    assert payloads[0]["base_sha"] == SHA1


# ---------- EGM 评审按 base_sha 检出：本地缺失时 fetch ----------


def _seed_hidden_commit_repo(root: Path) -> tuple[Path, str, str]:
    """裸仓里存在一个不在任何 ref 上的 commit（模拟上轮 MR head 被强推/删分支）。"""
    seed = root / "seed"
    seed.mkdir(parents=True)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q", "-b", "master", str(seed)], check=True)
    (seed / "README.md").write_text("# repo\n", encoding="utf-8")
    subprocess.run([*git, "add", "-A"], cwd=seed, check=True)
    subprocess.run([*git, "commit", "-qm", "init"], cwd=seed, check=True)
    subprocess.run([*git, "checkout", "-qb", "feature/old"], cwd=seed, check=True)
    (seed / "old.txt").write_text("committed\n", encoding="utf-8")
    subprocess.run([*git, "add", "-A"], cwd=seed, check=True)
    subprocess.run([*git, "commit", "-qm", "old head"], cwd=seed, check=True)
    hidden = _rev(seed, "HEAD")
    subprocess.run(
        [*git, "reset", "--hard", "HEAD~1"],
        cwd=seed,
        check=True,
        capture_output=True,
    )
    kept = _rev(seed, "HEAD")
    bare = root / "repo.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(bare)], check=True)
    # clone 前已 reset，bare 收不到 hidden 对象；把 seed 的 hidden 对象推成临时分支再删 ref，
    # 让对象留在 bare 对象库里但没有任何 ref 可达。
    subprocess.run(
        [*git, "push", "-q", str(bare), f"{hidden}:refs/heads/__hidden"],
        cwd=seed,
        check=True,
    )
    subprocess.run(
        ["git", "--git-dir", str(bare), "update-ref", "-d", "refs/heads/__hidden"], check=True
    )
    subprocess.run(
        ["git", "--git-dir", str(bare), "config", "uploadpack.allowAnySHA1InWant", "true"],
        check=True,
    )
    return bare, kept, hidden


async def test_exec_egm_review_fetches_missing_base_sha(tmp_path, monkeypatch):
    bare, _kept, hidden = _seed_hidden_commit_repo(tmp_path)
    _patch_runner_side_effects(monkeypatch)
    seen: dict = {}

    async def fake_claude(args, env, *, cwd=None, prompt=None, partial=False):
        seen["head"] = _rev(Path(cwd), "HEAD")
        seen["prompt"] = prompt
        yield {"kind": "result", "text": ""}

    monkeypatch.setattr(runner_mod, "run_claude", fake_claude)

    runner = Runner(workdir=tmp_path / "home")
    results: list[tuple] = []

    async def fake_result(task_id, status, error=None, data=None):
        results.append((status, error, data))

    monkeypatch.setattr(runner, "_result", fake_result)
    payload = {
        "requirement_id": 9601,
        "egm_review_id": 1,
        "design_md": "# 方案\n",
        "review_mode": "light",
        "claude_env": {},
        "git_http_url": f"file://{bare}",
        "git_token": "",
        "default_branch": "master",
        "repos": [
            {
                "system_id": 1,
                "name": "repo",
                "path": "team/repo",
                "role": "primary",
                "git_http_url": f"file://{bare}",
                "default_branch": "master",
                "base_ref": "feature/old",
                "base_sha": hidden,
            }
        ],
    }
    art = runner._egm_dir(payload, "review-8")

    async def fake_claude_with_report(args, env, *, cwd=None, prompt=None, partial=False):
        (art / "consolidated_review_report.md").write_text(
            "# 评审结论\n\n## 阻塞项\n- 无\n", encoding="utf-8"
        )
        (art / "findings.json").write_text(
            '{"verdict":"pass","blockers":[],"suggestions":[]}', encoding="utf-8"
        )
        async for evt in fake_claude(args, env, cwd=cwd, prompt=prompt, partial=partial):
            yield evt

    monkeypatch.setattr(runner_mod, "run_claude", fake_claude_with_report)

    await runner._exec_egm_review(8, payload)

    assert seen["head"] == hidden
    assert f"team/repo@{hidden}" in seen["prompt"]
    status, _error, data = results[0]
    assert status == "done" and data["status"] == "reviewed"
    assert data["report_md"].startswith(f"评审基线：team/repo@{hidden}\n\n")