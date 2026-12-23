"""删除需求门槛：MR 已关闭/已合入的终端态可删并级联清理；开放流程仍拦截。"""
from __future__ import annotations

import pytest
from conftest import login_as
from sqlalchemy import func, select

from vega.jobs import MR_CLOSED_MARK
from vega.models import (
    DevTask,
    DevTaskEvent,
    MrReview,
    PlanAttachment,
    PlanEvent,
    PlanMessage,
    PlanReview,
    PlanVersion,
    Requirement,
    RequirementDoc,
    RequirementSystem,
    RunnerTask,
    utcnow,
)


@pytest.fixture
async def auth(client, db, seeded):
    token, person = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    return person


async def _new_req(client, seeded, title):
    r = await client.post(
        "/api/requirements", json={"system_id": seeded["project"].id, "title": title}
    )
    assert r.status_code == 200, r.text
    return r.json()


async def _count(db, model, *conds):
    return await db.scalar(select(func.count()).select_from(model).where(*conds))


async def test_delete_closed_and_merged_mr_cascades_clean(client, db, seeded, auth):
    person = seeded["person"]
    req = await _new_req(client, seeded, "终端态可删")
    pid = seeded["project"].id
    closed_task = DevTask(
        requirement_id=req["id"],
        system_id=pid,
        code=f"TASK-{req['code']}-1",
        creator_id=person.id,
        status="done",
        mr_iid=83,
        error=f"{MR_CLOSED_MARK}（GitLab MR 已关闭）",
    )
    merged_task = DevTask(
        requirement_id=req["id"],
        system_id=pid,
        code=f"TASK-{req['code']}-2",
        creator_id=person.id,
        status="done",
        mr_iid=117,
        merged_at=utcnow(),
    )
    rt = RunnerTask(
        type="dev_task",
        payload={},
        status="done",
        requirement_id=req["id"],
    )
    db.add_all([closed_task, merged_task, rt])
    await db.flush()

    doc = RequirementDoc(requirement_id=req["id"], filename="需求.md", content=b"# x")
    version = PlanVersion(requirement_id=req["id"], content="# 方案")
    msg = PlanMessage(requirement_id=req["id"], role="user", content="hi")
    db.add_all([doc, version, msg])
    await db.flush()
    review = PlanReview(
        requirement_id=req["id"],
        plan_version_id=version.id,
        runner_task_id=rt.id,
        status="done",
    )
    db.add(review)
    db.add(PlanAttachment(
        requirement_id=req["id"],
        message_id=msg.id,
        uploaded_by=person.id,
        filename="a.png",
        mime="image/png",
        size=1,
        content=b"x",
    ))
    db.add(PlanEvent(
        requirement_id=req["id"],
        runner_task_id=rt.id,
        message_id=msg.id,
        seq=1,
        kind="raw",
        payload={},
    ))
    db.add(DevTaskEvent(dev_task_id=closed_task.id, seq=1, kind="raw", payload={}))
    db.add(MrReview(
        system_id=pid,
        group_id=seeded["group"].id,
        mr_iid=83,
        head_sha="a" * 40,
        verdict="approve",
    ))
    db.add(MrReview(
        system_id=pid,
        group_id=seeded["group"].id,
        mr_iid=117,
        head_sha="b" * 40,
        verdict="approve",
        flow_state="merged",
    ))
    other_review = MrReview(
        system_id=pid,
        group_id=seeded["group"].id,
        mr_iid=999,
        head_sha="c" * 40,
        verdict="approve",
    )
    db.add(other_review)
    await db.commit()

    r = await client.delete(f"/api/requirements/{req['id']}")
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "code": req["code"]}

    assert await _count(db, Requirement, Requirement.id == req["id"]) == 0
    assert await _count(db, RequirementDoc, RequirementDoc.requirement_id == req["id"]) == 0
    assert await _count(db, PlanVersion, PlanVersion.requirement_id == req["id"]) == 0
    assert await _count(db, PlanReview, PlanReview.requirement_id == req["id"]) == 0
    assert await _count(db, PlanMessage, PlanMessage.requirement_id == req["id"]) == 0
    assert await _count(db, PlanAttachment, PlanAttachment.requirement_id == req["id"]) == 0
    assert await _count(db, PlanEvent, PlanEvent.requirement_id == req["id"]) == 0
    assert await _count(db, RequirementSystem, RequirementSystem.requirement_id == req["id"]) == 0
    assert await _count(db, DevTask, DevTask.requirement_id == req["id"]) == 0
    assert await _count(db, DevTaskEvent, DevTaskEvent.dev_task_id == closed_task.id) == 0
    assert await _count(db, RunnerTask, RunnerTask.id == rt.id) == 0
    for iid in (83, 117):
        assert await _count(
            db, MrReview, MrReview.system_id == pid, MrReview.mr_iid == iid
        ) == 0
    # 其它 MR 的评审记录不受影响
    assert await db.get(MrReview, other_review.id) is not None
    await db.delete(await db.get(MrReview, other_review.id))
    await db.commit()


async def test_open_mr_created_still_blocked(client, db, seeded, auth):
    req = await _new_req(client, seeded, "开放 MR")
    db.add(DevTask(
        requirement_id=req["id"],
        code=f"TASK-{req['code']}-1",
        creator_id=seeded["person"].id,
        status="mr_created",
        mr_iid=55,
    ))
    await db.commit()
    r = await client.delete(f"/api/requirements/{req['id']}")
    assert r.status_code == 400 and "不能删除" in r.json()["detail"]
    assert await db.get(Requirement, req["id"]) is not None


async def test_failed_task_with_open_mr_still_blocked(client, db, seeded, auth):
    req = await _new_req(client, seeded, "失败但 MR 未收尾")
    db.add(DevTask(
        requirement_id=req["id"],
        code=f"TASK-{req['code']}-1",
        creator_id=seeded["person"].id,
        status="failed",
        mr_iid=66,
        error="执行失败",
    ))
    await db.commit()
    r = await client.delete(f"/api/requirements/{req['id']}")
    assert r.status_code == 400 and "不能删除" in r.json()["detail"]
    assert await db.get(Requirement, req["id"]) is not None


async def test_running_runner_task_still_blocked(client, db, seeded, auth):
    req = await _new_req(client, seeded, "还有生成中任务")
    db.add(DevTask(
        requirement_id=req["id"],
        code=f"TASK-{req['code']}-1",
        creator_id=seeded["person"].id,
        status="done",
        mr_iid=44,
        error=MR_CLOSED_MARK,
    ))
    db.add(RunnerTask(
        type="dev_task",
        payload={},
        status="running",
        requirement_id=req["id"],
    ))
    await db.commit()
    r = await client.delete(f"/api/requirements/{req['id']}")
    assert r.status_code == 400 and "先停止" in r.json()["detail"]
    assert await db.get(Requirement, req["id"]) is not None
