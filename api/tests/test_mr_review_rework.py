"""MR 初审 modify → 方案返工：入队带需求关联、收尾反查兜底、返工轮次上限。"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from vega.gitlab import GitlabClient
from vega.models import (
    DevTask,
    MrReview,
    NotifyLog,
    Requirement,
    RunnerTask,
)
from vega.queue import enqueue
from vega.routers.runner_api import _finish_mr_review
from vega.routers.webhooks import _enqueue_mr_review_if_needed
from vega.schemas import TaskResultIn

SHA = "a" * 40
SHA2 = "b" * 40
SHA3 = "c" * 40
CHANGES = [{"new_path": "api/vega/x.py"}]


def _mr_payload(*, iid: int = 7, sha: str = SHA, system_id: int | None = None) -> dict:
    return {
        "project_id": system_id,
        "author": {"name": "张三"},
        "object_attributes": {
            "iid": iid,
            "title": "feat: x",
            "action": "update",
            "source_branch": "feature/x",
            "target_branch": "nightly",
            "last_commit": {"id": sha},
        },
    }


async def _patch_gl(monkeypatch, notes: list[str], *, sha: str = SHA):
    async def fake_changes(self, client, system_id, mr_iid):
        return CHANGES

    async def fake_detail(self, client, system_id, mr_iid):
        return {"sha": sha}

    async def fake_pipelines(self, client, system_id, mr_iid):
        return []

    async def fake_note(self, client, system_id, mr_iid, body):
        notes.append(body)
        return {}

    for name, fake in (
        ("mr_changes", fake_changes),
        ("mr_detail", fake_detail),
        ("mr_pipelines", fake_pipelines),
        ("add_mr_note", fake_note),
    ):
        monkeypatch.setattr(GitlabClient, name, fake)


@pytest.fixture(autouse=True)
async def _cleanup(db, seeded):
    yield
    for t in (
        await db.scalars(
            select(RunnerTask).where(RunnerTask.type.in_(("mr_review", "plan_turn")))
        )
    ).all():
        await db.delete(t)
    for r in (
        await db.scalars(select(MrReview).where(MrReview.system_id == seeded["project"].id))
    ).all():
        await db.delete(r)
    for n in (
        await db.scalars(select(NotifyLog).where(NotifyLog.group_id == seeded["group"].id))
    ).all():
        await db.delete(n)
    reqs = (
        await db.scalars(select(Requirement).where(Requirement.code.like("REQ-MRR-%")))
    ).all()
    for r in reqs:
        for t in (
            await db.scalars(select(DevTask).where(DevTask.requirement_id == r.id))
        ).all():
            await db.delete(t)
        await db.delete(r)
    await db.commit()


@pytest.fixture
async def mr_ctx(db, seeded):
    req = Requirement(
        system_id=seeded["project"].id,
        code=f"REQ-MRR-{uuid.uuid4().hex[:8]}",
        title="评审返工验证",
        status="confirmed",
        claimant_id=seeded["person"].id,
    )
    db.add(req)
    await db.flush()
    dev_task = DevTask(
        requirement_id=req.id,
        system_id=seeded["project"].id,
        code=f"TASK-MRR-{uuid.uuid4().hex[:8]}",
        status="mr_created",
        creator_id=seeded["person"].id,
        mr_iid=7,
        title="feat: x",
    )
    db.add(dev_task)
    await db.commit()
    return {"req": req, "dev_task": dev_task}


async def _review_task(db, seeded, *, iid: int = 7, sha: str = SHA, requirement_id=None):
    db.add(
        MrReview(
            system_id=seeded["project"].id,
            group_id=seeded["group"].id,
            mr_iid=iid,
            head_sha=sha,
            title="feat: x",
            changed_files=["api/vega/x.py"],
            verdict="pending",
        )
    )
    await db.flush()
    return await enqueue(
        db,
        type="mr_review",
        payload={
            "system_id": seeded["project"].id,
            "mr": {"iid": iid, "title": "feat: x", "sha": sha},
            "changed_files": ["api/vega/x.py"],
        },
        requirement_id=requirement_id,
    )


def _modify_body(sha: str = SHA) -> TaskResultIn:
    return TaskResultIn(
        status="done",
        data={
            "status": "reviewed",
            "verdict": "modify",
            "summary": "有阻塞项",
            "issues": [{"file": "api/vega/x.py", "line": 3, "severity": "high", "note": "空指针"}],
            "head_sha": sha,
        },
    )


async def _plan_turns(db, req_id: int) -> list[RunnerTask]:
    return list(
        (
            await db.scalars(
                select(RunnerTask).where(
                    RunnerTask.requirement_id == req_id, RunnerTask.type == "plan_turn"
                )
            )
        ).all()
    )


async def test_mr_review_modify_triggers_rework(db, seeded, mr_ctx, monkeypatch):
    """(a) modify → start_rework：轮次 1 / planning / 返工 plan_turn 入队 / plan_rework 通知。"""
    notes: list[str] = []
    await _patch_gl(monkeypatch, notes)
    task = await _review_task(db, seeded, requirement_id=mr_ctx["req"].id)

    await _finish_mr_review(db, task, _modify_body())
    await db.commit()

    req = mr_ctx["req"]
    assert req.rework_round == 1
    assert req.rework_state == "planning"
    turns = await _plan_turns(db, req.id)
    assert len(turns) == 1
    assert turns[0].payload["rework"] is True
    assert turns[0].payload["rework_round"] == 1
    logs = (
        await db.scalars(
            select(NotifyLog).where(
                NotifyLog.group_id == seeded["group"].id, NotifyLog.reason == "plan_rework"
            )
        )
    ).all()
    assert any("方案返工" in n.content for n in logs)


async def test_mr_review_modify_third_time_stops_at_round_cap(db, seeded, mr_ctx, monkeypatch):
    """(b) 第 3 次 modify 已达 MAX_ROUNDS=2：不返工，转人工通知。"""
    notes: list[str] = []
    await _patch_gl(monkeypatch, notes)
    req = mr_ctx["req"]

    # 第 1 轮
    t1 = await _review_task(db, seeded, sha=SHA, requirement_id=req.id)
    await _finish_mr_review(db, t1, _modify_body(SHA))
    await db.commit()
    assert req.rework_round == 1 and req.rework_state == "planning"

    # 模拟第 1 轮结束（未通过，状态让出），第 2 次 modify 进入第 2 轮
    req.rework_state = None
    await db.commit()
    t2 = await _review_task(db, seeded, sha=SHA2, requirement_id=req.id)
    await _finish_mr_review(db, t2, _modify_body(SHA2))
    await db.commit()
    assert req.rework_round == 2 and req.rework_state == "planning"

    # 模拟第 2 轮结束，第 3 次 modify 不再返工
    req.rework_state = None
    await db.commit()
    t3 = await _review_task(db, seeded, sha=SHA3, requirement_id=req.id)
    await _finish_mr_review(db, t3, _modify_body(SHA3))
    await db.commit()

    assert req.rework_round == 2
    assert req.rework_state is None
    assert len(await _plan_turns(db, req.id)) == 2
    logs = (
        await db.scalars(
            select(NotifyLog).where(
                NotifyLog.group_id == seeded["group"].id, NotifyLog.reason == "plan_rework"
            )
        )
    ).all()
    assert any("返工次数已用尽" in n.content for n in logs)


async def test_enqueue_mr_review_carries_requirement_and_dev_task(
    db, seeded, mr_ctx, monkeypatch
):
    """(c) 入队路径：关联到 DevTask 的 MR 带上 requirement_id / dev_task_id。"""
    notes: list[str] = []
    await _patch_gl(monkeypatch, notes)
    seeded["project"].audit_prefixes = ["api/"]
    await db.commit()

    await _enqueue_mr_review_if_needed(
        seeded["group"].id,
        seeded["project"].gitlab_project_id,
        _mr_payload(iid=7, system_id=seeded["project"].gitlab_project_id),
    )
    task = await db.scalar(
        select(RunnerTask).where(RunnerTask.type == "mr_review")
    )
    assert task is not None
    assert task.requirement_id == mr_ctx["req"].id
    assert task.dev_task_id == mr_ctx["dev_task"].id


async def test_enqueue_external_mr_has_no_requirement(db, seeded, mr_ctx, monkeypatch):
    """(d) 外部 MR 无 DevTask：requirement_id / dev_task_id 为空，不报错。"""
    notes: list[str] = []
    await _patch_gl(monkeypatch, notes)
    seeded["project"].audit_prefixes = ["api/"]
    await db.commit()

    await _enqueue_mr_review_if_needed(
        seeded["group"].id,
        seeded["project"].gitlab_project_id,
        _mr_payload(iid=99, system_id=seeded["project"].gitlab_project_id),
    )
    task = await db.scalar(
        select(RunnerTask).where(RunnerTask.type == "mr_review")
    )
    assert task is not None
    assert task.requirement_id is None and task.dev_task_id is None


async def test_finish_mr_review_modify_falls_back_to_dev_task(db, seeded, mr_ctx, monkeypatch):
    """收尾兜底：旧 mr_review 任务 requirement_id 为空时按 (系统, MR) 反查任务启动返工。"""
    notes: list[str] = []
    await _patch_gl(monkeypatch, notes)
    task = await _review_task(db, seeded, requirement_id=None)

    await _finish_mr_review(db, task, _modify_body())
    await db.commit()

    req = mr_ctx["req"]
    assert req.rework_round == 1
    assert req.rework_state == "planning"
    assert len(await _plan_turns(db, req.id)) == 1


async def test_finish_mr_review_modify_without_dev_task_skips_safely(
    db, seeded, mr_ctx, monkeypatch
):
    """(d) 无 DevTask 的 MR modify：安全跳过，不触发返工、不抛错。"""
    notes: list[str] = []
    await _patch_gl(monkeypatch, notes)
    task = await _review_task(db, seeded, iid=99, requirement_id=None)

    await _finish_mr_review(db, task, _modify_body())
    await db.commit()

    review = await db.scalar(select(MrReview).where(MrReview.mr_iid == 99))
    assert review is not None and review.verdict == "modify"
    req = mr_ctx["req"]
    assert req.rework_round == 0 and req.rework_state is None
    assert await _plan_turns(db, req.id) == []
