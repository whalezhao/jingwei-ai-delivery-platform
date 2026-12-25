"""MR 创建幂等与失败任务重派：已有 MR 的 failed 任务恢复 mr_created，开发提示词带 AM 指引。"""

from __future__ import annotations

import uuid
from pathlib import Path

from sqlalchemy import select

from vega.models import DevTask, Requirement, RunnerTask
from vega.routers.tasks import enqueue_dev_task


async def _seed_task(db, seeded, *, status: str = "failed", mr_iid: int | None = None):
    suffix = uuid.uuid4().hex[:8]
    req = Requirement(
        system_id=seeded["project"].id,
        code=f"REQ-MRI-{suffix}",
        title="MR 幂等测试",
        status="confirmed",
        plan_md="1. 实现功能",
    )
    db.add(req)
    await db.flush()
    task = DevTask(
        requirement_id=req.id,
        system_id=seeded["project"].id,
        code=f"TASK-REQ-MRI-{suffix}-1",
        title="MR 幂等测试",
        status=status,
        creator_id=seeded["person"].id,
        branch=f"feature/test/{seeded['person'].gitlab_username}/REQ-MRI-{suffix}/t1",
        mr_iid=mr_iid,
        mr_url=f"http://gitlab.test/team/repo/-/merge_requests/{mr_iid}" if mr_iid else None,
        error="MR 创建失败：409 Conflict" if mr_iid else None,
        retry_count=2,
    )
    db.add(task)
    await db.commit()
    return req, task


async def _runner_tasks(db, task_id: int) -> list[RunnerTask]:
    return list(
        (await db.scalars(select(RunnerTask).where(RunnerTask.dev_task_id == task_id))).all()
    )


async def test_dispatch_failed_task_with_mr_restores_mr_created(db, seeded, admin_client):
    req, task = await _seed_task(db, seeded, status="failed", mr_iid=120)

    r = await admin_client.post(f"/api/dev-tasks/{task.id}/dispatch")
    assert r.status_code == 200, r.text
    assert r.json()["reused_mr_iid"] == 120

    await db.refresh(task)
    assert task.status == "mr_created"
    assert task.mr_iid == 120
    assert task.error is None and task.dispatch_error is None
    assert task.retry_count == 0
    assert await _runner_tasks(db, task.id) == []


async def test_dispatch_failed_task_without_mr_requeues(db, seeded, admin_client):
    req, task = await _seed_task(db, seeded, status="failed", mr_iid=None)

    r = await admin_client.post(f"/api/dev-tasks/{task.id}/dispatch")
    assert r.status_code == 200, r.text
    assert "reused_mr_iid" not in r.json()

    await db.refresh(task)
    assert task.status == "queued"
    rows = await _runner_tasks(db, task.id)
    assert len(rows) == 1 and rows[0].type == "dev_task"


async def test_enqueue_dev_prompt_includes_am_knowledge_and_skill_guidance(db, seeded):
    req, task = await _seed_task(db, seeded, status="pending", mr_iid=None)
    task.error = None
    await db.commit()

    branch, err = await enqueue_dev_task(db, task, req, seeded["project"], seeded["group"])
    assert err is None and branch

    rt = await db.scalar(
        select(RunnerTask)
        .where(RunnerTask.dev_task_id == task.id)
        .order_by(RunnerTask.id.desc())
    )
    assert rt is not None
    prompt = rt.payload["prompt"]
    for token in (
        "<knowledge_tools>",
        "<skill_tools>",
        "<tdai_memory_tools>",
        "x-tdai-service-id",
        "wiki",
        "skill-bridge",
        "memory-bridge",
        "没有这些块",
    ):
        assert token in prompt


def test_runner_claude_md_includes_am_guidance():
    md = Path(__file__).resolve().parents[1] / "runner-claude.md"
    text = md.read_text(encoding="utf-8")
    for token in (
        "<knowledge_tools>",
        "<skill_tools>",
        "<tdai_memory_tools>",
        "x-tdai-service-id",
        "wiki",
        "skill-bridge",
        "memory-bridge",
    ):
        assert token in text


async def test_finish_dev_task_reuses_existing_open_mr(db, seeded, monkeypatch):
    import httpx

    from vega.routers import runner_api
    from vega.routers.runner_api import _finish_dev_task
    from vega.schemas import TaskResultIn

    req, dev = await _seed_task(db, seeded, status="running", mr_iid=None)
    rt = RunnerTask(
        type="dev_task",
        payload={},
        requirement_id=req.id,
        dev_task_id=dev.id,
        status="claimed",
    )
    db.add(rt)
    await db.commit()

    project = seeded["project"]
    existing = {
        "iid": 120,
        "state": "opened",
        "source_branch": dev.branch,
        "web_url": "http://gitlab.test/team/repo/-/merge_requests/120",
    }
    posts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            posts.append(request.url.path)
            return httpx.Response(500, json={"message": "should not create"})
        if "/repository/branches/" in request.url.path:
            return httpx.Response(200, json={"name": "nightly"})
        if request.url.path.endswith("/repository/compare"):
            return httpx.Response(
                200, json={"commits": [{"id": "x"}], "diffs": [{"new_path": "a.py"}]}
            )
        if request.url.path.endswith("/merge_requests"):
            return httpx.Response(200, json=[existing])
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    monkeypatch.setattr(
        runner_api,
        "client_ctx",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    await _finish_dev_task(
        db, rt, TaskResultIn(status="done", data={"status": "pushed", "branch": dev.branch})
    )
    await db.commit()
    await db.refresh(dev)
    assert dev.status == "mr_created", dev.error
    assert dev.mr_iid == 120
    assert dev.mr_url == existing["web_url"]
    assert dev.error is None
    assert posts == []


async def test_finish_dev_task_timeout_error_keeps_retryable_class_name(db, seeded, monkeypatch):
    import httpx

    from vega.jobs import is_retryable_dev_error
    from vega.routers.runner_api import _finish_dev_task
    from vega.schemas import TaskResultIn
    from vega.gitlab import GitlabClient

    req, dev = await _seed_task(db, seeded, status="running", mr_iid=None)
    rt = RunnerTask(
        type="dev_task",
        payload={},
        requirement_id=req.id,
        dev_task_id=dev.id,
        status="claimed",
    )
    db.add(rt)
    await db.commit()

    async def fake_branch_exists(self, client, project_id, branch):
        return True

    async def fake_compare(self, client, project_id, from_ref, to_ref):
        return {"commits": [{"id": "x"}], "diffs": [{"new_path": "a.py"}]}

    async def timeout_create(self, client, project_id, **kwargs):
        raise httpx.ReadTimeout("")

    async def fake_notify(*args, **kwargs):
        return True

    monkeypatch.setattr(GitlabClient, "branch_exists", fake_branch_exists)
    monkeypatch.setattr(GitlabClient, "compare_refs", fake_compare)
    monkeypatch.setattr(GitlabClient, "create_mr", timeout_create)
    monkeypatch.setattr("vega.routers.runner_api.notify", fake_notify)

    await _finish_dev_task(
        db, rt, TaskResultIn(status="done", data={"status": "pushed", "branch": dev.branch})
    )
    await db.commit()
    await db.refresh(dev)
    assert dev.status == "failed"
    assert dev.error == "MR 创建失败：ReadTimeout"
    assert is_retryable_dev_error(dev.error)
