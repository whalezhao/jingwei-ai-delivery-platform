"""方案返工回路：轮次上限、修订稿自动成版并直接派发开发任务（跳过方案评审）。"""

from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import select

from vega import rework
from vega.config import get_settings
from vega.crypto import decrypt
from vega.models import (
    DevTask,
    NotifyLog,
    PlanMessage,
    PlanReview,
    PlanVersion,
    Requirement,
    RunnerTask,
)

PLAN_TEXT = "说明\n<!-- vega:plan:begin -->\n# 修订方案\n<!-- vega:plan:end -->\n"


def _task_headers(task) -> str:
    env = json.loads(decrypt(get_settings().secret_key, task.secrets))["claude_env"]
    return env["ANTHROPIC_CUSTOM_HEADERS"]


async def _latest_rework_turn(db, req_id: int) -> RunnerTask:
    task = await db.scalar(
        select(RunnerTask)
        .where(
            RunnerTask.requirement_id == req_id,
            RunnerTask.type == "plan_turn",
        )
        .order_by(RunnerTask.id.desc())
        .limit(1)
    )
    assert task is not None
    return task


@pytest.fixture
async def req(db, seeded):
    row = Requirement(
        system_id=seeded["project"].id,
        code=f"REQ-REWORK-{uuid.uuid4().hex[:8]}",
        title="返工验证",
        status="confirmed",
        claimant_id=seeded["person"].id,
    )
    db.add(row)
    await db.commit()
    yield row
    # 本用例会真入队评测任务，清掉避免影响其他用例
    for t in (
        await db.scalars(select(RunnerTask).where(RunnerTask.requirement_id == row.id))
    ).all():
        await db.delete(t)
    for r in (
        await db.scalars(select(PlanReview).where(PlanReview.requirement_id == row.id))
    ).all():
        await db.delete(r)
    for v in (
        await db.scalars(select(PlanVersion).where(PlanVersion.requirement_id == row.id))
    ).all():
        await db.delete(v)
    for t in (
        await db.scalars(select(DevTask).where(DevTask.requirement_id == row.id))
    ).all():
        await db.delete(t)
    await db.commit()


async def _notify_logs(db, group_id: int) -> list[NotifyLog]:
    return list(
        (
            await db.scalars(
                select(NotifyLog)
                .where(NotifyLog.group_id == group_id, NotifyLog.reason == "plan_rework")
                .order_by(NotifyLog.id)
            )
        ).all()
    )


async def test_start_rework_stops_at_round_cap(db, req):
    req.rework_round = rework.MAX_ROUNDS
    await db.commit()

    assert await rework.start_rework(db, req.id, "findings") is False
    assert req.rework_state == "blocked"


async def test_start_rework_is_idempotent_while_running(db, req):
    req.rework_state = "planning"
    await db.commit()

    assert await rework.start_rework(db, req.id, "findings") is False
    assert req.rework_round == 0


async def test_plan_turn_done_builds_version_and_dispatches_without_review(
    db, seeded, req
):
    req.rework_state = "planning"
    req.rework_round = 1
    await db.commit()

    assert await rework.on_plan_turn_done(db, req, PLAN_TEXT, {"rework": True}) is True
    await db.refresh(req)
    versions = (
        await db.scalars(select(PlanVersion).where(PlanVersion.requirement_id == req.id))
    ).all()
    assert [v.content for v in versions] == ["# 修订方案"]
    assert versions[0].is_final is True
    assert req.rework_state is None
    assert req.status == "confirmed"
    assert req.plan_md == "# 修订方案"

    # 跳过方案评审：不建 PlanReview / egm_review 任务
    assert (
        await db.scalars(select(PlanReview).where(PlanReview.requirement_id == req.id))
    ).all() == []
    runner_tasks = (
        await db.scalars(select(RunnerTask).where(RunnerTask.requirement_id == req.id))
    ).all()
    assert all(t.type != "egm_review" for t in runner_tasks)

    # 直接派发开发任务，且任务归属本轮返工
    dev_tasks = (
        await db.scalars(select(DevTask).where(DevTask.requirement_id == req.id))
    ).all()
    assert len(dev_tasks) == 1
    assert dev_tasks[0].rework_round == 1
    dev_rts = [t for t in runner_tasks if t.type == "dev_task"]
    assert len(dev_rts) == 1 and dev_rts[0].status == "queued"

    logs = await _notify_logs(db, seeded["group"].id)
    assert logs and "返工方案已直接派发（跳过方案评审）" in logs[-1].content


async def test_plan_turn_without_block_stops_the_loop(db, seeded, req):
    req.rework_state = "planning"
    await db.commit()

    assert not await rework.on_plan_turn_done(db, req, "只有说明，没有方案块", {"rework": True})
    assert req.rework_state is None
    assert (
        await db.scalars(select(PlanVersion).where(PlanVersion.requirement_id == req.id))
    ).all() == []
    logs = await _notify_logs(db, seeded["group"].id)
    assert logs and "方案返工未产出方案块" in logs[-1].content


async def test_plan_turn_done_all_no_change_closes_loop_and_notifies(db, seeded, req):
    """返工方案所有系统无改动：dispatch 400 被收口，不建任务、状态归零并通知。"""
    no_change = (
        "<!-- vega:plan:begin -->\n"
        "## 改动点（按仓库）\n"
        "### team/repo\n- 是否有改动：否（无改动）\n本仓无需修改。\n"
        "<!-- vega:plan:end -->\n"
    )
    req.rework_state = "planning"
    req.rework_round = 1
    await db.commit()

    assert await rework.on_plan_turn_done(db, req, no_change, {"rework": True}) is False
    await db.refresh(req)
    assert req.rework_state is None
    assert (
        await db.scalars(select(DevTask).where(DevTask.requirement_id == req.id))
    ).all() == []
    assert (
        await db.scalars(select(PlanReview).where(PlanReview.requirement_id == req.id))
    ).all() == []
    logs = await _notify_logs(db, seeded["group"].id)
    assert logs and "无法定稿派发" in logs[-1].content and "无改动" in logs[-1].content


async def test_non_rework_turn_is_ignored(db, req):
    await db.commit()
    assert not await rework.on_plan_turn_done(db, req, PLAN_TEXT, {})


async def test_start_rework_ignores_default_am_when_not_picked(db, seeded, req):
    """系统/研发组/成员都配了默认绑定，方案对话没显式选 → 返工不带 AM 头。"""
    proj = seeded["project"]
    proj.am_team_id = "team-sys"
    proj.am_agent_id = "agent-sys"
    await db.commit()

    assert await rework.start_rework(db, req.id, "findings") is True
    await db.refresh(req)
    assert req.rework_team_id is None and req.rework_agent_id is None
    headers = _task_headers(await _latest_rework_turn(db, req.id))
    assert "x-team-id" not in headers and "x-agent-id" not in headers


async def test_start_rework_uses_explicit_plan_pick(db, seeded, req):
    """方案对话最后一条用户消息显式选了团队+专家 → 返工带同一组 AM 头。"""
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

    assert await rework.start_rework(db, req.id, "findings") is True
    await db.refresh(req)
    assert req.rework_team_id == "team-p" and req.rework_agent_id == "agt-p"
    headers = _task_headers(await _latest_rework_turn(db, req.id))
    assert "x-team-id: team-p" in headers and "x-agent-id: agt-p" in headers


async def test_on_review_done_refreshes_am_pick_before_auto_rework(db, seeded, req):
    """进入自动修订轮前刷新 rework 团队/专家，不沿用上一轮旧值；复审再阻塞则停止自动循环。"""
    proj = seeded["project"]
    proj.am_team_id = "team-sys"
    proj.am_agent_id = "agent-sys"
    req.status = "confirmed"
    req.rework_state = "reviewing"
    req.rework_round = 0
    req.rework_team_id = "team-stale"
    req.rework_agent_id = "agt-stale"
    version = PlanVersion(requirement_id=req.id, version=1, content=PLAN_TEXT)
    db.add(version)
    db.add(
        PlanMessage(
            requirement_id=req.id,
            role="user",
            mode="plan",
            team_id="team-new",
            agent_id="agt-new",
            content="换专家",
        )
    )
    await db.flush()
    review1 = PlanReview(
        requirement_id=req.id,
        plan_version_id=version.id,
        status="done",
        findings=[{"title": "阻塞", "severity": "Blocker", "description": "x"}],
    )
    db.add(review1)
    await db.commit()
    await db.refresh(req)
    await db.refresh(review1)

    await rework.on_review_done(db, review1)
    await db.commit()
    await db.refresh(req)
    assert req.rework_round == 1 and req.rework_state == "planning"
    assert req.rework_team_id == "team-new" and req.rework_agent_id == "agt-new"
    turns = (
        await db.scalars(
            select(RunnerTask).where(
                RunnerTask.requirement_id == req.id, RunnerTask.type == "plan_turn"
            )
        )
    ).all()
    assert len(turns) == 1
    headers = _task_headers(await _latest_rework_turn(db, req.id))
    assert "x-team-id: team-new" in headers and "x-agent-id: agt-new" in headers

    # 复审再阻塞：已达自动修订上限，停止自动循环，不再派下一轮
    req.rework_state = "reviewing"
    db.add(PlanMessage(requirement_id=req.id, role="user", mode="plan", content="不用专家"))
    review2 = PlanReview(
        requirement_id=req.id,
        plan_version_id=version.id,
        status="done",
        findings=[{"title": "阻塞", "severity": "Blocker", "description": "y"}],
    )
    db.add(review2)
    await db.commit()
    await db.refresh(req)
    await db.refresh(review2)

    await rework.on_review_done(db, review2)
    await db.commit()
    await db.refresh(req)
    assert req.rework_round == 1 and req.rework_state == "blocked"
    turns = (
        await db.scalars(
            select(RunnerTask).where(
                RunnerTask.requirement_id == req.id, RunnerTask.type == "plan_turn"
            )
        )
    ).all()
    assert len(turns) == 1


def test_prompt_restricts_scope_and_keeps_plan_markers():
    class _Req:
        code = "REQ-1"
        title = "返工约束"
        plan_md = "# 上一版"

    prompt = rework._prompt(_Req(), "- [high] api/x.py:3 (本轮引入) 空指针")
    assert "只修复" in prompt and "MR 评审" in prompt
    for kw in ("禁止顺带重构", "全量补测", "拆大函数"):
        assert kw in prompt
    assert "涉及文件" in prompt and "验证方式" in prompt
    assert "<!-- vega:plan:begin -->" in prompt and "<!-- vega:plan:end -->" in prompt
    assert "REQ-1" in prompt and "返工约束" in prompt and "# 上一版" in prompt

    plan_prompt = rework._prompt(_Req(), "## 阻塞项\n- 契约不一致", source="plan")
    assert "方案评审" in plan_prompt and "MR 评审" not in plan_prompt
    assert "只修列出的阻塞项；评审建议可一并采纳，但不要扩大改写范围" in plan_prompt
    assert "<!-- vega:plan:begin -->" in plan_prompt
    assert "REQ-1" in plan_prompt and "# 上一版" in plan_prompt