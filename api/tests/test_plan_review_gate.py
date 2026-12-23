"""方案评审硬门禁 + 唯一派发路径 + 返工通知 + force 定稿异常回退。"""

from __future__ import annotations

import json
import uuid
from datetime import timedelta

import pytest
from conftest import login_as
from sqlalchemy import select

from vega import rework
from vega.config import get_settings
from vega.crypto import decrypt
from vega.models import (
    DevTask,
    NotifyLog,
    Person,
    PlanMessage,
    PlanReview,
    PlanVersion,
    Requirement,
    RunnerTask,
    System,
    SystemOwner,
)

PLAN_PASS = "## 改动点（按仓库）\n### team/repo\n- 是否有改动：是\n- 改接口\n"
PLAN_MULTI = (
    "## 改动点（按仓库）\n"
    "### team/repo\n- 是否有改动：是\n- 改接口\n"
    "### team/svc2\n- 是否有改动：否（无改动）\n无需修改。\n"
)
BLOCKERS = [
    {
        "title": f"阻塞 {i}",
        "severity": "Blocker",
        "scope": "章节",
        "description": "问题",
        "recommendation": "改法",
    }
    for i in range(1, 4)
]


def _task_env(task) -> dict:
    return json.loads(decrypt(get_settings().secret_key, task.secrets))["claude_env"]


@pytest.fixture
async def gate_cleanup(db):
    """清掉本文件入队的任务，避免后续 /runner/next 用例领到测试残留。"""
    req_ids: list[int] = []
    yield req_ids
    if not req_ids:
        return
    for rt in (
        await db.scalars(select(RunnerTask).where(RunnerTask.requirement_id.in_(req_ids)))
    ).all():
        rt.status = "done"
    await db.commit()


async def _as_person(client, db, seeded):
    token, person = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    return person


async def _add_system(db, group, *, path="team/svc2", name="svc2", prefix="SVC2") -> System:
    s = System(
        group_id=group.id,
        gitlab_project_id=uuid.uuid4().int % 100000,
        path=path,
        name=name,
        code_prefix=prefix,
        default_branch="main",
        mr_target_branch="main",
    )
    db.add(s)
    await db.flush()
    return s


async def _mk_claimed_req(client, db, seeded, cleanup, *, title="门禁需求", system_ids=None):
    payload = {"system_id": seeded["project"].id, "title": title}
    if system_ids is not None:
        payload["system_ids"] = system_ids
    r = await client.post("/api/requirements", json=payload)
    assert r.status_code == 200, r.text
    req_id = r.json()["id"]
    cleanup.append(req_id)
    assert (await client.post(f"/api/requirements/{req_id}/claim")).status_code == 200
    req = await db.get(Requirement, req_id)
    await db.refresh(req)
    return req


async def _add_version(db, req_id: int, content: str, version: int = 1) -> PlanVersion:
    v = PlanVersion(requirement_id=req_id, version=version, content=content)
    db.add(v)
    await db.commit()
    await db.refresh(v)
    return v


async def _rework_req(db, seeded, cleanup, *, status="confirmed", rework_state=None, round_no=0):
    req = Requirement(
        system_id=seeded["project"].id,
        code=f"REQ-GATE-{uuid.uuid4().hex[:8]}",
        title="门禁返工",
        status=status,
        claimant_id=seeded["person"].id,
        rework_state=rework_state,
        rework_round=round_no,
    )
    db.add(req)
    await db.flush()
    cleanup.append(req.id)
    return req


async def test_finalize_gate_requires_passed_review_and_skips_no_change(
    client, db, seeded, gate_cleanup
):
    await _as_person(client, db, seeded)
    svc = await _add_system(db, seeded["group"])
    await db.commit()
    req = await _mk_claimed_req(
        client, db, seeded, gate_cleanup, title="门禁主流程", system_ids=[svc.id]
    )
    req_id = req.id
    version_id = (await _add_version(db, req_id, PLAN_MULTI)).id
    url = f"/api/requirements/{req_id}/plan-versions/{version_id}/finalize"

    # 该版本没有评审 → 409，不建任何任务
    r = await client.post(url)
    assert r.status_code == 409 and "尚未完成评审" in r.json()["detail"]

    # 评审 running → 409
    review = PlanReview(requirement_id=req_id, plan_version_id=version_id, status="running")
    db.add(review)
    await db.commit()
    await db.refresh(review)
    r = await client.post(url)
    assert r.status_code == 409 and "评审进行中/未完成" in r.json()["detail"]
    assert (
        await db.scalars(select(DevTask).where(DevTask.requirement_id == req_id))
    ).all() == []

    # 评审 done 但有 2 个阻塞项 → 409，仍不建任务
    review.status = "done"
    review.findings = BLOCKERS[:2]
    await db.commit()
    r = await client.post(url)
    assert r.status_code == 409 and "2 个阻塞项" in r.json()["detail"]
    assert (
        await db.scalars(select(DevTask).where(DevTask.requirement_id == req_id))
    ).all() == []

    # 该版本已通过，但同一需求有更新的 running 评审 → 409
    review.findings = []
    await db.commit()
    v2_id = (await _add_version(db, req_id, PLAN_MULTI, version=2)).id
    running2 = PlanReview(requirement_id=req_id, plan_version_id=v2_id, status="running")
    db.add(running2)
    await db.commit()
    await db.refresh(running2)
    r = await client.post(url)
    assert r.status_code == 409 and "更新的评审进行中" in r.json()["detail"]

    # 更新的评审也通过 → 定稿成功；no-change 仓不建任务
    running2.status = "done"
    running2.findings = []
    await db.commit()
    r = await client.post(url)
    assert r.status_code == 200, r.text
    tasks = list(
        (await db.scalars(select(DevTask).where(DevTask.requirement_id == req_id))).all()
    )
    assert len(tasks) == 1 and tasks[0].system_id == seeded["project"].id
    rts = list(
        (
            await db.scalars(
                select(RunnerTask).where(
                    RunnerTask.requirement_id == req_id, RunnerTask.type == "dev_task"
                )
            )
        ).all()
    )
    assert len(rts) == 1
    v1_row = await db.get(PlanVersion, version_id)
    v2_row = await db.get(PlanVersion, v2_id)
    await db.refresh(v1_row)
    await db.refresh(v2_row)
    assert v1_row.is_final is True and v2_row.is_final is False


async def test_finalize_force_admin_only_and_notifies(
    client, admin_client, db, seeded, gate_cleanup
):
    person = await _as_person(client, db, seeded)
    person.octo_uid = "uid-claimant"
    owner = Person(
        name="项目负责人",
        username=f"owner-{uuid.uuid4().hex[:8]}",
        octo_uid="uid-owner",
    )
    db.add(owner)
    await db.flush()
    db.add(SystemOwner(system_id=seeded["project"].id, person_id=owner.id))
    await db.commit()

    req = await _mk_claimed_req(client, db, seeded, gate_cleanup, title="强制跳过评审")
    req_id = req.id
    version_id = (await _add_version(db, req_id, PLAN_PASS)).id
    group_id = seeded["group"].id
    review = PlanReview(
        requirement_id=req_id,
        plan_version_id=version_id,
        status="done",
        findings=BLOCKERS[:1],
    )
    db.add(review)
    await db.commit()
    url = f"/api/requirements/{req_id}/plan-versions/{version_id}/finalize"

    # 认领人本人不是管理员：force 也不行
    r = await client.post(url, params={"force": "true"})
    assert r.status_code == 403
    # 管理员 force 成功，建任务并通知认领人 + 项目负责人
    r = await admin_client.post(url, params={"force": "true"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "confirmed"
    tasks = list(
        (await db.scalars(select(DevTask).where(DevTask.requirement_id == req_id))).all()
    )
    assert len(tasks) == 1
    logs = list(
        (
            await db.scalars(
                select(NotifyLog).where(
                    NotifyLog.group_id == group_id,
                    NotifyLog.reason == "plan_force_finalize",
                )
            )
        ).all()
    )
    assert len(logs) == 1
    assert "管理员强制跳过方案评审定稿" in logs[0].content
    assert set(logs[0].mentioned_uids) == {"uid-claimant", "uid-owner"}


async def test_on_review_done_blockers_enqueues_next_round_without_task(
    db, seeded, gate_cleanup
):
    req = await _rework_req(db, seeded, gate_cleanup, status="confirmed", rework_state="reviewing")
    await db.flush()
    version = PlanVersion(requirement_id=req.id, version=1, content=PLAN_PASS)
    db.add(version)
    await db.flush()
    review = PlanReview(
        requirement_id=req.id,
        plan_version_id=version.id,
        status="done",
        findings=BLOCKERS,
        report_md="## 阻塞项\n- 阻塞 1\n- 阻塞 2\n- 阻塞 3",
    )
    db.add(review)
    await db.commit()
    await db.refresh(req)
    await db.refresh(review)

    await rework.on_review_done(db, review)
    await db.commit()
    await db.refresh(req)

    assert req.rework_round == 1 and req.rework_state == "planning"
    assert (
        await db.scalars(select(DevTask).where(DevTask.requirement_id == req.id))
    ).all() == []
    turns = list(
        (
            await db.scalars(
                select(RunnerTask).where(
                    RunnerTask.requirement_id == req.id, RunnerTask.type == "plan_turn"
                )
            )
        ).all()
    )
    assert len(turns) == 1 and turns[0].payload["rework_round"] == 1
    logs = list(
        (
            await db.scalars(
                select(NotifyLog)
                .where(
                    NotifyLog.group_id == seeded["group"].id,
                    NotifyLog.reason == "plan_rework",
                )
                .order_by(NotifyLog.id)
            )
        ).all()
    )
    assert logs
    latest = logs[-1].content
    assert "方案评审未通过：3 个阻塞项，进入第 1 轮修订" in latest
    assert "通过复审" not in latest and "方案评审通过" not in latest


async def test_on_review_done_max_round_blocks_without_task(db, seeded, gate_cleanup):
    req = await _rework_req(
        db,
        seeded,
        gate_cleanup,
        status="confirmed",
        rework_state="reviewing",
        round_no=rework.PLAN_REVIEW_MAX_ROUNDS,
    )
    await db.flush()
    version = PlanVersion(requirement_id=req.id, version=1, content=PLAN_PASS)
    db.add(version)
    await db.flush()
    review = PlanReview(
        requirement_id=req.id,
        plan_version_id=version.id,
        status="done",
        findings=BLOCKERS,
    )
    db.add(review)
    await db.commit()
    await db.refresh(req)
    await db.refresh(review)

    await rework.on_review_done(db, review)
    await db.commit()
    await db.refresh(req)

    assert req.rework_state == "blocked"
    assert (
        await db.scalars(select(DevTask).where(DevTask.requirement_id == req.id))
    ).all() == []
    assert (
        await db.scalars(
            select(RunnerTask).where(
                RunnerTask.requirement_id == req.id, RunnerTask.type == "plan_turn"
            )
        )
    ).all() == []
    logs = list(
        (
            await db.scalars(
                select(NotifyLog)
                .where(
                    NotifyLog.group_id == seeded["group"].id,
                    NotifyLog.reason == "plan_rework",
                )
                .order_by(NotifyLog.id)
            )
        ).all()
    )
    assert logs and "方案评审仍有 3 个阻塞项，已达自动修订上限，请人工处理或管理员强制定稿" in logs[-1].content
    assert "停" in logs[-1].content or "上限" in logs[-1].content


async def test_plan_review_chain_allows_only_one_auto_rework_round(db, seeded, gate_cleanup):
    """首次阻塞 → 自动修订 1 轮 → 修订稿跳过评审直接派发；历史 reviewing 状态再阻塞则停止自动循环。"""
    req = await _rework_req(db, seeded, gate_cleanup, status="confirmed", rework_state="reviewing")
    await db.flush()
    version = PlanVersion(requirement_id=req.id, version=1, content=PLAN_PASS)
    db.add(version)
    await db.flush()
    review1 = PlanReview(
        requirement_id=req.id,
        plan_version_id=version.id,
        status="done",
        findings=BLOCKERS[:1],
        report_md="## 阻塞项\n- 契约不一致",
    )
    db.add(review1)
    await db.commit()
    await db.refresh(req)
    await db.refresh(review1)

    await rework.on_review_done(db, review1)
    await db.commit()
    await db.refresh(req)
    assert req.rework_round == 1 and req.rework_state == "planning"
    turns = list(
        (
            await db.scalars(
                select(RunnerTask).where(
                    RunnerTask.requirement_id == req.id, RunnerTask.type == "plan_turn"
                )
            )
        ).all()
    )
    assert len(turns) == 1 and turns[0].payload["rework_round"] == 1

    # 修订轮产出方案块 → 跳过方案评审，直接定稿并派发开发任务
    assert await rework.on_plan_turn_done(
        db, req, PLAN_PASS.join(["<!-- vega:plan:begin -->\n", "\n<!-- vega:plan:end -->"]),
        {"rework": True},
    )
    await db.commit()
    await db.refresh(req)
    assert req.rework_state is None
    version2 = await db.scalar(
        select(PlanVersion)
        .where(PlanVersion.requirement_id == req.id, PlanVersion.version == 2)
    )
    assert version2 is not None and version2.is_final is True
    assert (
        await db.scalars(
            select(PlanReview).where(PlanReview.plan_version_id == version2.id)
        )
    ).all() == []
    assert (
        await db.scalars(select(DevTask).where(DevTask.requirement_id == req.id))
    ).all() != []

    # 历史 reviewing 状态回调：复审仍有阻塞且已达自动修订上限 → 停止自动循环，不再派下一轮修订
    req.rework_state = "reviewing"
    await db.commit()
    review2 = PlanReview(
        requirement_id=req.id,
        plan_version_id=version2.id,
        status="done",
        findings=BLOCKERS,
        report_md="## 阻塞项\n- 阻塞 1",
    )
    db.add(review2)
    await db.commit()
    await db.refresh(review2)

    await rework.on_review_done(db, review2)
    await db.commit()
    await db.refresh(req)
    assert req.rework_round == 1 and req.rework_state == "blocked"
    turns = list(
        (
            await db.scalars(
                select(RunnerTask).where(
                    RunnerTask.requirement_id == req.id, RunnerTask.type == "plan_turn"
                )
            )
        ).all()
    )
    assert len(turns) == 1
    logs = list(
        (
            await db.scalars(
                select(NotifyLog)
                .where(
                    NotifyLog.group_id == seeded["group"].id,
                    NotifyLog.reason == "plan_rework",
                )
                .order_by(NotifyLog.id)
            )
        ).all()
    )
    assert "方案评审仍有 3 个阻塞项，已达自动修订上限，请人工处理或管理员强制定稿" in logs[-1].content


async def test_on_review_done_pass_dispatches_and_notifies(client, db, seeded, gate_cleanup):
    await _as_person(client, db, seeded)
    req = await _rework_req(db, seeded, gate_cleanup, status="confirmed", rework_state="reviewing", round_no=1)
    await db.flush()
    version = PlanVersion(requirement_id=req.id, version=1, content=PLAN_PASS)
    db.add(version)
    await db.flush()
    review = PlanReview(
        requirement_id=req.id,
        plan_version_id=version.id,
        status="done",
        findings=[],
    )
    db.add(review)
    await db.commit()
    await db.refresh(req)
    await db.refresh(review)

    await rework.on_review_done(db, review)
    await db.commit()
    await db.refresh(req)
    assert req.rework_state is None and req.status == "confirmed"
    tasks = list(
        (await db.scalars(select(DevTask).where(DevTask.requirement_id == req.id))).all()
    )
    assert len(tasks) == 1
    logs = list(
        (
            await db.scalars(
                select(NotifyLog)
                .where(
                    NotifyLog.group_id == seeded["group"].id,
                    NotifyLog.reason == "plan_rework",
                )
                .order_by(NotifyLog.id)
            )
        ).all()
    )
    assert logs and "方案评审通过（0 阻塞项），已定稿并派发开发任务" in logs[-1].content


async def test_on_review_done_unfinished_notifies_without_dispatch(db, seeded, gate_cleanup):
    req = await _rework_req(db, seeded, gate_cleanup, status="claimed", rework_state="reviewing")
    await db.flush()
    review = PlanReview(
        requirement_id=req.id,
        status="incomplete",
        report_md="评审结果解析失败",
    )
    db.add(review)
    await db.commit()
    await db.refresh(req)
    await db.refresh(review)

    await rework.on_review_done(db, review)
    await db.commit()
    await db.refresh(req)
    assert req.rework_state is None
    assert (
        await db.scalars(select(DevTask).where(DevTask.requirement_id == req.id))
    ).all() == []
    logs = list(
        (
            await db.scalars(
                select(NotifyLog)
                .where(
                    NotifyLog.group_id == seeded["group"].id,
                    NotifyLog.reason == "plan_rework",
                )
                .order_by(NotifyLog.id)
            )
        ).all()
    )
    assert logs and "方案评审未完成" in logs[-1].content
    assert "方案评审通过" not in logs[-1].content


async def test_force_finalize_then_blockers_rolls_back_unclaimed_tasks(
    client, admin_client, db, seeded, gate_cleanup
):
    await _as_person(client, db, seeded)
    req = await _mk_claimed_req(client, db, seeded, gate_cleanup, title="强制定稿后回退")
    req_id = req.id
    version_id = (await _add_version(db, req_id, PLAN_PASS)).id
    group_id = seeded["group"].id
    url = f"/api/requirements/{req_id}/plan-versions/{version_id}/finalize"
    assert (await admin_client.post(url, params={"force": "true"})).status_code == 200

    req = await db.get(Requirement, req_id)
    version = await db.get(PlanVersion, version_id)
    await db.refresh(req)
    await db.refresh(version)
    assert req.status == "confirmed" and version.is_final is True
    devs = list(
        (await db.scalars(select(DevTask).where(DevTask.requirement_id == req_id))).all()
    )
    assert len(devs) == 1 and devs[0].status in ("pending", "queued")
    rts = list(
        (
            await db.scalars(
                select(RunnerTask).where(
                    RunnerTask.requirement_id == req_id, RunnerTask.status == "queued"
                )
            )
        ).all()
    )
    assert rts

    # 定稿后评审才返回阻塞项
    review = PlanReview(
        requirement_id=req_id,
        plan_version_id=version_id,
        status="done",
        findings=BLOCKERS[:2],
        report_md="## 阻塞项\n- 阻塞 1\n- 阻塞 2",
    )
    db.add(review)
    await db.commit()
    await db.refresh(review)
    await rework.on_review_done(db, review)
    await db.commit()

    await db.refresh(req)
    await db.refresh(version)
    await db.refresh(devs[0])
    assert req.status == "claimed"
    assert version.is_final is False
    assert devs[0].status == "failed"
    assert devs[0].error == "方案评审有阻塞（2 项），已回退定稿，请修订后重新定稿"
    for rt in rts:
        await db.refresh(rt)
        assert rt.status == "cancelled"
    logs = list(
        (
            await db.scalars(
                select(NotifyLog)
                .where(
                    NotifyLog.group_id == group_id,
                    NotifyLog.reason == "plan_rework",
                )
                .order_by(NotifyLog.id)
            )
        ).all()
    )
    assert logs and "方案评审未通过，已自动回退定稿" in logs[-1].content
    assert "2 个阻塞项" in logs[-1].content
    assert "通过复审" not in logs[-1].content


async def test_force_review_blockers_with_running_task_only_notifies(db, seeded, gate_cleanup):
    req = await _rework_req(db, seeded, gate_cleanup, status="confirmed", rework_state=None)
    await db.flush()
    version = PlanVersion(requirement_id=req.id, version=1, content=PLAN_PASS, is_final=True)
    db.add(version)
    await db.flush()
    dev = DevTask(
        requirement_id=req.id,
        system_id=seeded["project"].id,
        code=f"TASK-GATE-{uuid.uuid4().hex[:8]}",
        status="running",
        creator_id=seeded["person"].id,
        title=req.title,
    )
    db.add(dev)
    await db.flush()
    rt = RunnerTask(
        type="dev_task",
        payload={},
        status="running",
        dev_task_id=dev.id,
        requirement_id=req.id,
    )
    db.add(rt)
    review = PlanReview(
        requirement_id=req.id,
        plan_version_id=version.id,
        status="done",
        findings=BLOCKERS,
    )
    db.add(review)
    await db.commit()
    await db.refresh(req)
    await db.refresh(version)
    await db.refresh(dev)
    await db.refresh(rt)
    await db.refresh(review)

    await rework.on_review_done(db, review)
    await db.commit()
    await db.refresh(req)
    await db.refresh(version)
    await db.refresh(dev)
    await db.refresh(rt)

    # 已有任务进入 running：不回退、不取消，只通知人工处理
    assert req.status == "confirmed"
    assert version.is_final is True
    assert dev.status == "running" and dev.error is None
    assert rt.status == "running"
    logs = list(
        (
            await db.scalars(
                select(NotifyLog)
                .where(
                    NotifyLog.group_id == seeded["group"].id,
                    NotifyLog.reason == "plan_rework",
                )
                .order_by(NotifyLog.id)
            )
        ).all()
    )
    assert logs and "需人工处理" in logs[-1].content
    assert "3 个阻塞项" in logs[-1].content


async def test_plan_review_out_exposes_mode(client, db, seeded, gate_cleanup):
    await _as_person(client, db, seeded)
    req = await _mk_claimed_req(client, db, seeded, gate_cleanup, title="评审模式")
    r = await client.post(f"/api/requirements/{req.id}/docs/from-ai", json={"content": "# 需求\n"})
    doc_id = r.json()["id"]
    assert (
        await client.post(f"/api/requirements/{req.id}/docs/{doc_id}/finalize")
    ).status_code == 200
    r = await client.post(
        f"/api/requirements/{req.id}/plan-versions", json={"content": "# 方案\n正文"}
    )
    vid = r.json()["id"]
    r = await client.post(
        f"/api/requirements/{req.id}/plan/review",
        json={"plan_version_id": vid, "mode": "egm"},
    )
    assert r.status_code == 200, r.text
    rev = r.json()
    assert rev["mode"] == "egm"
    listed = (await client.get(f"/api/requirements/{req.id}/plan/reviews")).json()
    assert listed and listed[0]["id"] == rev["id"] and listed[0]["mode"] == "egm"


async def test_plan_review_uses_explicit_plan_pick_only(client, db, seeded, gate_cleanup):
    """方案评审只跟方案讨论最后一条用户消息的显式选择走；系统/研发组默认绑定不参与。"""
    await _as_person(client, db, seeded)
    proj = seeded["project"]
    proj.am_team_id = "team-sys"
    proj.am_agent_id = "agent-sys"
    await db.commit()
    req = await _mk_claimed_req(client, db, seeded, gate_cleanup, title="评审 AM")
    r = await client.post(f"/api/requirements/{req.id}/docs/from-ai", json={"content": "# 需求\n"})
    doc_id = r.json()["id"]
    assert (
        await client.post(f"/api/requirements/{req.id}/docs/{doc_id}/finalize")
    ).status_code == 200
    r = await client.post(
        f"/api/requirements/{req.id}/plan-versions", json={"content": "# 方案\n正文"}
    )
    vid = r.json()["id"]

    async def _latest_review_headers() -> str:
        await db.commit()
        task = await db.scalar(
            select(RunnerTask)
            .where(
                RunnerTask.requirement_id == req.id,
                RunnerTask.type == "egm_review",
            )
            .order_by(RunnerTask.id.desc())
            .limit(1)
        )
        assert task is not None
        return _task_env(task)["ANTHROPIC_CUSTOM_HEADERS"]

    async def _finish_running() -> None:
        await db.commit()
        rows = (
            await db.scalars(
                select(PlanReview).where(
                    PlanReview.requirement_id == req.id, PlanReview.status == "running"
                )
            )
        ).all()
        for row in rows:
            row.status = "done"
        await db.commit()

    # 方案讨论未选（没有用户消息）→ 系统配了默认也不带 AM 头
    r = await client.post(f"/api/requirements/{req.id}/plan/review", json={"plan_version_id": vid})
    assert r.status_code == 200, r.text
    headers = await _latest_review_headers()
    assert "x-team-id" not in headers and "x-agent-id" not in headers

    # 最后一条用户消息显式选了团队+专家 → 评审带同一组
    await _finish_running()
    db.add(
        PlanMessage(
            requirement_id=req.id,
            role="user",
            mode="plan",
            team_id="team-p",
            agent_id="agt-p",
            content="选专家",
        )
    )
    await db.commit()
    r = await client.post(f"/api/requirements/{req.id}/plan/review", json={"plan_version_id": vid})
    assert r.status_code == 200, r.text
    headers = await _latest_review_headers()
    assert "x-team-id: team-p" in headers and "x-agent-id: agt-p" in headers

    # 下一轮用户清空选择 → 评审也不再带 AM 头
    await _finish_running()
    db.add(PlanMessage(requirement_id=req.id, role="user", mode="plan", content="不用专家"))
    await db.commit()
    r = await client.post(f"/api/requirements/{req.id}/plan/review", json={"plan_version_id": vid})
    assert r.status_code == 200, r.text
    headers = await _latest_review_headers()
    assert "x-team-id" not in headers and "x-agent-id" not in headers


async def test_non_final_version_blocker_review_does_not_rollback(db, seeded, gate_cleanup):
    """v2 已定稿后 v1 的阻塞评审迟到：不回退 v2 已派发的任务，只通知人工。"""
    req = await _rework_req(db, seeded, gate_cleanup, status="confirmed", rework_state=None)
    await db.flush()
    v1 = PlanVersion(requirement_id=req.id, version=1, content=PLAN_PASS)
    db.add(v1)
    await db.flush()
    v2 = PlanVersion(requirement_id=req.id, version=2, content=PLAN_PASS, is_final=True)
    db.add(v2)
    await db.flush()
    dev = DevTask(
        requirement_id=req.id,
        system_id=seeded["project"].id,
        code=f"TASK-GATE-{uuid.uuid4().hex[:8]}",
        status="queued",
        creator_id=seeded["person"].id,
        title=req.title,
    )
    db.add(dev)
    await db.flush()
    rt = RunnerTask(
        type="dev_task",
        payload={},
        status="queued",
        dev_task_id=dev.id,
        requirement_id=req.id,
    )
    db.add(rt)
    review = PlanReview(
        requirement_id=req.id,
        plan_version_id=v1.id,
        status="done",
        findings=BLOCKERS,
    )
    db.add(review)
    await db.commit()
    await db.refresh(req)
    await db.refresh(v2)
    await db.refresh(dev)
    await db.refresh(rt)
    await db.refresh(review)

    await rework.on_review_done(db, review)
    await db.commit()
    await db.refresh(req)
    await db.refresh(v2)
    await db.refresh(dev)
    await db.refresh(rt)

    assert req.status == "confirmed"
    assert v2.is_final is True
    assert dev.status == "queued" and dev.error is None
    assert rt.status == "queued"
    logs = list(
        (
            await db.scalars(
                select(NotifyLog)
                .where(
                    NotifyLog.group_id == seeded["group"].id,
                    NotifyLog.reason == "plan_rework",
                )
                .order_by(NotifyLog.id)
            )
        ).all()
    )
    assert logs and "未自动回退" in logs[-1].content


async def test_pre_finalize_latest_review_same_version_still_rolls_back(
    client, admin_client, db, seeded, gate_cleanup
):
    """真实 force 流程：评审先创建（created_at 早于定稿）但仍是该版本最新评审 → 仍应回退。"""
    await _as_person(client, db, seeded)
    req = await _mk_claimed_req(client, db, seeded, gate_cleanup, title="评审先于定稿")
    req_id = req.id
    version_id = (await _add_version(db, req_id, PLAN_PASS)).id
    old_review = PlanReview(
        requirement_id=req_id,
        plan_version_id=version_id,
        status="done",
        findings=BLOCKERS,
    )
    db.add(old_review)
    await db.commit()
    await db.refresh(old_review)

    url = f"/api/requirements/{req_id}/plan-versions/{version_id}/finalize"
    assert (await admin_client.post(url, params={"force": "true"})).status_code == 200
    req = await db.get(Requirement, req_id)
    await db.refresh(req)
    # 评审创建早于最后一次定稿，但它仍是该版本最新（且唯一）评审
    old_review.created_at = req.updated_at - timedelta(seconds=5)
    await db.commit()
    devs = list(
        (await db.scalars(select(DevTask).where(DevTask.requirement_id == req_id))).all()
    )
    assert len(devs) == 1 and devs[0].status in ("pending", "queued")
    rts = list(
        (
            await db.scalars(
                select(RunnerTask).where(
                    RunnerTask.requirement_id == req_id, RunnerTask.status == "queued"
                )
            )
        ).all()
    )
    assert rts

    await rework.on_review_done(db, old_review)
    await db.commit()
    await db.refresh(req)
    version = await db.get(PlanVersion, version_id)
    await db.refresh(version)
    await db.refresh(devs[0])
    for rt in rts:
        await db.refresh(rt)
    assert req.status == "claimed"
    assert version.is_final is False
    assert devs[0].status == "failed"
    assert devs[0].error == "方案评审有阻塞（3 项），已回退定稿，请修订后重新定稿"
    assert all(rt.status == "cancelled" for rt in rts)
    logs = list(
        (
            await db.scalars(
                select(NotifyLog)
                .where(
                    NotifyLog.group_id == seeded["group"].id,
                    NotifyLog.reason == "plan_rework",
                )
                .order_by(NotifyLog.id)
            )
        ).all()
    )
    assert logs and "方案评审未通过，已自动回退定稿" in logs[-1].content


async def test_same_version_non_latest_review_does_not_rollback(db, seeded, gate_cleanup):
    """同一版本更早的迟到评审不是该版本最新评审：只通知人工，不回退。"""
    req = await _rework_req(db, seeded, gate_cleanup, status="confirmed", rework_state=None)
    await db.flush()
    version = PlanVersion(requirement_id=req.id, version=1, content=PLAN_PASS, is_final=True)
    db.add(version)
    await db.flush()
    dev = DevTask(
        requirement_id=req.id,
        system_id=seeded["project"].id,
        code=f"TASK-GATE-{uuid.uuid4().hex[:8]}",
        status="queued",
        creator_id=seeded["person"].id,
        title=req.title,
    )
    db.add(dev)
    await db.flush()
    rt = RunnerTask(
        type="dev_task",
        payload={},
        status="queued",
        dev_task_id=dev.id,
        requirement_id=req.id,
    )
    db.add(rt)
    old_review = PlanReview(
        requirement_id=req.id,
        plan_version_id=version.id,
        status="done",
        findings=BLOCKERS,
    )
    db.add(old_review)
    await db.flush()
    # 同版本更新的评审（最新评审）
    latest_review = PlanReview(
        requirement_id=req.id,
        plan_version_id=version.id,
        status="running",
    )
    db.add(latest_review)
    await db.commit()
    await db.refresh(req)
    await db.refresh(version)
    await db.refresh(dev)
    await db.refresh(rt)
    await db.refresh(old_review)

    await rework.on_review_done(db, old_review)
    await db.commit()
    await db.refresh(req)
    await db.refresh(version)
    await db.refresh(dev)
    await db.refresh(rt)

    assert req.status == "confirmed"
    assert version.is_final is True
    assert dev.status == "queued" and dev.error is None
    assert rt.status == "queued"
    logs = list(
        (
            await db.scalars(
                select(NotifyLog)
                .where(
                    NotifyLog.group_id == seeded["group"].id,
                    NotifyLog.reason == "plan_rework",
                )
                .order_by(NotifyLog.id)
            )
        ).all()
    )
    assert logs and "未自动回退" in logs[-1].content


async def test_on_review_done_pass_all_no_change_notifies_failure_without_task(
    db, seeded, gate_cleanup
):
    """返工复审通过但方案所有系统无改动：收口 400，不冒泡、不建任务、rework_state 归零并通知。"""
    req = await _rework_req(
        db, seeded, gate_cleanup, status="confirmed", rework_state="reviewing", round_no=1
    )
    await db.flush()
    no_change_plan = (
        "## 改动点（按仓库）\n"
        "### team/repo\n- 是否有改动：否（无改动）\n本仓无需修改。\n"
    )
    version = PlanVersion(requirement_id=req.id, version=1, content=no_change_plan)
    db.add(version)
    await db.flush()
    review = PlanReview(
        requirement_id=req.id,
        plan_version_id=version.id,
        status="done",
        findings=[],
    )
    db.add(review)
    await db.commit()
    await db.refresh(req)
    await db.refresh(review)

    await rework.on_review_done(db, review)
    await db.commit()
    await db.refresh(req)

    assert req.rework_state is None
    assert (
        await db.scalars(select(DevTask).where(DevTask.requirement_id == req.id))
    ).all() == []
    assert (
        await db.scalars(
            select(RunnerTask).where(
                RunnerTask.requirement_id == req.id, RunnerTask.type == "plan_turn"
            )
        )
    ).all() == []
    logs = list(
        (
            await db.scalars(
                select(NotifyLog)
                .where(
                    NotifyLog.group_id == seeded["group"].id,
                    NotifyLog.reason == "plan_rework",
                )
                .order_by(NotifyLog.id)
            )
        ).all()
    )
    assert logs
    latest = logs[-1].content
    assert "方案评审通过但无法定稿派发" in latest
    assert "无改动" in latest
    assert "已定稿并派发开发任务" not in latest
