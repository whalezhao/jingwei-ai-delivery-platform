"""需求终态（online）三重门槛：全部任务合入 + 每个涉及系统部署成功 + QA 测试执行完成。"""
from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from conftest import login_as
from sqlalchemy import select, text

from vega import deploy
from vega.models import (
    DeployEvent,
    DevTask,
    NotifyLog,
    Requirement,
    RequirementDoc,
    RunnerTask,
    utcnow,
)
from vega.terminal import (
    MR_CLOSED_MARK,
    NO_QA_TASK_REASON,
    mark_requirement_terminal,
    poll_requirements,
    repair_online_requirements,
    requirement_gate,
)


async def _ensure_qa_tables(db) -> None:
    """QA 表与 vega 同库；SQLite 测试库按需建最小列（与 test_workbench 保持同一 schema）。"""
    await db.execute(text("CREATE TABLE IF NOT EXISTS qa_test_tasks (id TEXT, requirement_id INTEGER)"))
    await db.execute(
        text(
            "CREATE TABLE IF NOT EXISTS qa_run_batches "
            "(id TEXT, task_id TEXT, environment_name TEXT, created_at TEXT)"
        )
    )
    await db.execute(
        text(
            "CREATE TABLE IF NOT EXISTS qa_runs "
            "(id TEXT, batch_id TEXT, status TEXT, total INTEGER, passed INTEGER, failed INTEGER, "
            "failure_kind TEXT, started_at TEXT, ended_at TEXT)"
        )
    )
    await db.commit()


async def _qa_rows(db, rid: int, statuses: list[str], *, failed: int = 0, failure_kind: str | None = None) -> None:
    await _ensure_qa_tables(db)
    uid = uuid.uuid4().hex[:8]
    tid, bid = f"tt-{uid}", f"b-{uid}"
    await db.execute(
        text("INSERT INTO qa_test_tasks (id, requirement_id) VALUES (:t, :r)"), {"t": tid, "r": rid}
    )
    await db.execute(
        text(
            "INSERT INTO qa_run_batches (id, task_id, environment_name, created_at) "
            "VALUES (:b, :t, :env, :c)"
        ),
        {"b": bid, "t": tid, "env": "测试环境", "c": utcnow().isoformat()},
    )
    for s in statuses:
        await db.execute(
            text(
                "INSERT INTO qa_runs (id, batch_id, status, total, passed, failed, failure_kind) "
                "VALUES (:id, :b, :s, 1, :p, :f, :k)"
            ),
            {
                "id": f"r-{uuid.uuid4().hex[:8]}",
                "b": bid,
                "s": s,
                "p": 1 if s == "succeeded" and not failed else 0,
                "f": failed,
                "k": failure_kind,
            },
        )
    await db.commit()


async def _req(db, seeded, *, status: str = "confirmed", task_status: str = "done", error: str | None = None,
               merged_minutes_ago: int = 120) -> Requirement:
    req = Requirement(
        system_id=seeded["project"].id,
        code=f"REQ-TERM-{uuid.uuid4().hex[:6]}",
        title="终态门槛",
        status=status,
        req_type="requirement",
        claimant_id=seeded["person"].id,
    )
    db.add(req)
    await db.flush()
    db.add(
        DevTask(
            requirement_id=req.id,
            system_id=seeded["project"].id,
            code=f"TASK-{req.code}-1",
            status=task_status,
            error=error,
            creator_id=seeded["person"].id,
            merged_at=utcnow() - timedelta(minutes=merged_minutes_ago) if task_status == "done" else None,
        )
    )
    await db.commit()
    await db.refresh(req)
    return req


async def _deploy(db, seeded, *, status: str = "success", ago_seconds: int = 0) -> DeployEvent:
    ev = DeployEvent(
        system_id=seeded["project"].id,
        gitlab_project_id=seeded["project"].gitlab_project_id,
        environment="test",
        ref=seeded["project"].mr_target_branch,
        sha=uuid.uuid4().hex,
        status=status,
        deployed_at=utcnow() - timedelta(seconds=ago_seconds),
    )
    db.add(ev)
    await db.commit()
    await db.refresh(ev)
    return ev


async def test_terminal_requires_all_three_gates_and_is_idempotent(db, seeded):
    req = await _req(db, seeded)
    gate = await requirement_gate(db, req)
    assert not gate.ready
    assert any(r.startswith("deploy:") for r in gate.reasons) and "qa:missing" in gate.reasons
    assert await mark_requirement_terminal(db, req.id) is False
    await db.refresh(req)
    assert req.status == "confirmed"

    await _deploy(db, seeded)
    gate = await requirement_gate(db, req)
    assert not gate.ready and "qa:missing" in gate.reasons
    assert (await poll_requirements(db))["promoted"] == 0

    await _qa_rows(db, req.id, ["succeeded"])
    assert await mark_requirement_terminal(db, req.id) is True
    await db.refresh(req)
    assert req.status == "online"
    # 幂等：再次评估不重复置状态/发通知
    assert await mark_requirement_terminal(db, req.id) is True
    logs = (
        await db.scalars(select(NotifyLog).where(NotifyLog.reason == "requirement_online"))
    ).all()
    assert sum(1 for log in logs if req.code in log.content) == 1
    # poll 不会再处理已上线需求
    assert (await poll_requirements(db))["promoted"] == 0


@pytest.mark.parametrize(
    ("statuses", "failed", "failure_kind", "ready"),
    [
        (["succeeded"], 0, None, True),
        (["succeeded"], 3, None, True),  # completed_with_failures：用例失败也算执行完成
        (["succeeded"], 2, "quota", True),  # 非用例原因失败不算真失败 → completed
        (["cancelled"], 0, None, False),
        (["succeeded", "cancelled"], 0, None, False),  # partial
        (["succeeded", "running"], 0, None, False),
        (["failed"], 0, None, False),
        ([], 0, None, False),
    ],
)
async def test_qa_status_gate(db, seeded, statuses, failed, failure_kind, ready):
    req = await _req(db, seeded)
    await _deploy(db, seeded)
    if statuses or True:
        await _qa_rows(db, req.id, statuses, failed=failed, failure_kind=failure_kind)
    gate = await requirement_gate(db, req)
    assert gate.ready is ready, gate.reasons


async def test_closed_mr_blocks_and_active_runs_block(db, seeded):
    closed = await _req(db, seeded, error=MR_CLOSED_MARK)
    await _deploy(db, seeded)
    await _qa_rows(db, closed.id, ["succeeded"])
    gate = await requirement_gate(db, closed)
    assert not gate.ready and "mr_closed" in gate.reasons

    req = await _req(db, seeded)
    await _deploy(db, seeded)
    await _qa_rows(db, req.id, ["succeeded"])
    task = await db.scalar(select(DevTask).where(DevTask.requirement_id == req.id))
    rt = RunnerTask(requirement_id=req.id, dev_task_id=task.id, status="running", type="dev", payload={})
    db.add(rt)
    await db.commit()
    gate = await requirement_gate(db, req)
    assert not gate.ready and "runner_active" in gate.reasons
    rt.status = "done"
    await db.commit()
    assert (await requirement_gate(db, req)).ready


async def test_deploy_before_merge_and_active_deploy_block(db, seeded):
    req = await _req(db, seeded, merged_minutes_ago=30)
    await _deploy(db, seeded, ago_seconds=3600)  # 部署早于合入
    await _qa_rows(db, req.id, ["succeeded"])
    gate = await requirement_gate(db, req)
    assert not gate.ready and any(r.startswith("deploy:") for r in gate.reasons)

    await _deploy(db, seeded)
    active = await _deploy(db, seeded, status="running")
    gate = await requirement_gate(db, req)
    assert not gate.ready and "deploy_running" in gate.reasons
    active.status = "failed"
    await db.commit()
    assert (await requirement_gate(db, req)).ready


async def test_deploy_event_triggers_qa_for_confirmed_merged_requirement(db, seeded, monkeypatch):
    seeded["project"].deploy_env_map = [{"gitlab": "test", "qa": "测试环境"}]
    await db.commit()
    req = await _req(db, seeded, status="confirmed")
    pending = await _req(db, seeded, status="confirmed", task_status="running")
    ev = await _deploy(db, seeded)
    calls: list[int] = []

    async def fake_qa(requirement_id, environment, deploy_event_id):
        calls.append(requirement_id)
        return ("ok", None)

    async def fake_notify(*_a, **_k):
        return True

    monkeypatch.setattr(deploy, "call_qa_run", fake_qa)
    monkeypatch.setattr(deploy, "notify", fake_notify)
    res = await deploy.handle_deploy_event(db, ev.id)
    assert req.code in res["triggered"]
    assert pending.code not in res["triggered"]
    assert req.id in calls and pending.id not in calls


async def test_repair_online_requirements(db, seeded):
    bad = await _req(db, seeded, status="online")
    report = await repair_online_requirements(db, [bad.id])
    assert [item["id"] for item in report] == [bad.id]
    await db.refresh(bad)
    assert bad.status == "online"  # 默认 dry-run
    report = await repair_online_requirements(db, [bad.id], apply=True)
    assert [item["id"] for item in report] == [bad.id]
    await db.refresh(bad)
    assert bad.status == "confirmed"

    good = await _req(db, seeded, status="online")
    await _deploy(db, seeded)
    await _qa_rows(db, good.id, ["succeeded"])
    assert await repair_online_requirements(db, [good.id], apply=True) == []
    await db.refresh(good)
    assert good.status == "online"


async def test_workbench_keeps_merged_ui_until_terminal(client, db, seeded):
    seeded["project"].deploy_env_map = [{"gitlab": "test", "qa": "测试环境"}]
    await db.commit()
    token, _ = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    req = await _req(db, seeded, status="confirmed")
    db.add(RequirementDoc(requirement_id=req.id, filename="需求.md", version=1, is_final=True, content=b"x"))
    await db.commit()
    params = {"system_id": seeded["project"].id}

    def ids(resp):
        return [r["id"] for r in resp.json()["requirements"]]

    # 全部任务合入但未部署/未测 → 仍留在工作台
    await _deploy(db, seeded)
    body = (await client.get("/api/workbench", params=params)).json()
    row = next(r for r in body["requirements"] if r["id"] == req.id)
    assert row["deploy"] is not None and row["test"] is None
    # 部署 + 测试完成但尚未轮询置 online → 仍可见
    await _qa_rows(db, req.id, ["succeeded"])
    assert req.id in ids(await client.get("/api/workbench", params=params))
    # 置 online 后真正终态 → 退场
    assert await mark_requirement_terminal(db, req.id, notify_online=False) is True
    assert req.id not in ids(await client.get("/api/workbench", params=params))


async def _mark_no_qa_task(db, seeded, req) -> None:
    db.add(
        NotifyLog(
            group_id=seeded["group"].id,
            content=f"⚠️ 需求 {req.code}《{req.title}》没有对应的测试任务",
            reason=NO_QA_TASK_REASON,
            ok=True,
        )
    )
    await db.commit()


async def test_no_qa_task_marker_allows_terminal_gate_and_repair_consistency(db, seeded):
    req = await _req(db, seeded)
    await _deploy(db, seeded)
    gate = await requirement_gate(db, req)
    assert not gate.ready and "qa:missing" in gate.reasons

    # 无测试任务通知落库后：部署齐全即视为通过 QA 门槛
    await _mark_no_qa_task(db, seeded, req)
    gate = await requirement_gate(db, req)
    assert gate.ready and gate.no_qa_task and gate.reasons == []
    assert await mark_requirement_terminal(db, req.id) is True
    await db.refresh(req)
    assert req.status == "online"
    online_logs = (
        await db.scalars(select(NotifyLog).where(NotifyLog.reason == "requirement_online"))
    ).all()
    matched = [row for row in online_logs if req.code in row.content]
    assert matched and "无 QA 测试" in matched[-1].content
    # 异常 online 修复复用同一门槛：有标记且部署齐全不误回退
    assert await repair_online_requirements(db, [req.id], apply=True) == []


async def test_no_qa_task_marker_still_requires_all_systems_deployed(db, seeded):
    req = await _req(db, seeded, status="online")
    await _mark_no_qa_task(db, seeded, req)
    gate = await requirement_gate(db, req)
    assert not gate.ready and any(r.startswith("deploy:") for r in gate.reasons)
    # 未部署时即使有标记也不放行，异常 online 会被回退为 confirmed
    report = await repair_online_requirements(db, [req.id], apply=True)
    assert [item["id"] for item in report] == [req.id]
    assert any(r.startswith("deploy:") for r in report[0]["reasons"])
    await db.refresh(req)
    assert req.status == "confirmed"
    assert await mark_requirement_terminal(db, req.id) is False
