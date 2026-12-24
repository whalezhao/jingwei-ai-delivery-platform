"""僵死任务兜底（任务租约）+ 结果回调幂等：活节点超时收尾、死节点交给回队、续约与迟到结果语义。"""

from __future__ import annotations

import time
import uuid
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select

from vega import lease
from vega.config import get_settings
from vega.crypto import encrypt
from vega.models import (
    DevGroup,
    DevTask,
    GroupMember,
    Person,
    PersonGitlabAccount,
    PlanMessage,
    Requirement,
    RunnerNode,
    RunnerTask,
    System,
    utcnow,
)
from vega.queue import requeue_dead_nodes


@pytest.fixture(autouse=True)
def _reset_lease():
    lease.reset()
    yield
    lease.reset()


async def _seed_dev_task(db, *, heartbeat_age_minutes: float = 0) -> dict:
    suffix = uuid.uuid4().hex[:8]
    db.add(
        Person(
            name=f"lease-{suffix}",
            username=f"lease-{suffix}",
            gitlab_username=f"lease-{suffix}",
        )
    )
    await db.flush()
    person = (await db.scalars(select(Person).where(Person.username == f"lease-{suffix}"))).one()
    group = DevGroup(
        name=f"lease-g-{suffix}",
        gitlab_base_url="http://gitlab.lease.test",
        gitlab_token_enc=encrypt(get_settings().secret_key, "gl-token"),
    )
    db.add(group)
    await db.flush()
    account = PersonGitlabAccount(
        person_id=person.id,
        base_url="http://gitlab.lease.test",
        username=f"lease-{suffix}",
        token_enc=encrypt(get_settings().secret_key, "gl-token"),
    )
    db.add(account)
    await db.flush()
    db.add(GroupMember(group_id=group.id, person_id=person.id, gitlab_account_id=account.id))
    project = System(
        group_id=group.id,
        gitlab_project_id=uuid.uuid4().int % 10_000_000,
        path=f"team/lease-{suffix}",
        name=f"lease-{suffix}",
        code_prefix="LSE",
        default_branch="main",
        mr_target_branch="main",
    )
    db.add(project)
    await db.flush()
    node = RunnerNode(
        name=f"lease-node-{suffix}",
        token_hash=f"x-{suffix}",
        status="online",
        last_heartbeat=utcnow() - timedelta(minutes=heartbeat_age_minutes),
    )
    db.add(node)
    await db.flush()
    req = Requirement(
        system_id=project.id, code=f"REQ-LSE-{suffix}", title="租约测试", status="planning"
    )
    db.add(req)
    await db.flush()
    dev = DevTask(
        requirement_id=req.id,
        system_id=project.id,
        code=f"TASK-REQ-LSE-{suffix}",
        title="租约测试",
        status="running",
        creator_id=person.id,
    )
    db.add(dev)
    await db.flush()
    rt = RunnerTask(
        type="dev_task",
        status="running",
        runner_id=node.id,
        runner_boot_id="boot",
        requirement_id=req.id,
        dev_task_id=dev.id,
        claimed_at=utcnow(),
        payload={"requirement_id": req.id, "dev_task_id": dev.id, "system_id": project.id},
    )
    db.add(rt)
    await db.commit()
    return {"person": person, "group": group, "project": project, "req": req, "dev": dev, "rt": rt}


async def _runner_client(client: httpx.AsyncClient, token: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=client._transport,
        base_url="http://api.test",
        headers={"Authorization": f"Bearer {token}"},
    )


async def test_sweep_finalizes_stale_lease_on_alive_node(db):
    data = await _seed_dev_task(db)
    rt, dev = data["rt"], data["dev"]
    rt_id, dev_id = rt.id, dev.id
    lease.touch(rt_id, now=time.monotonic() - 100)

    assert await lease.sweep_stale_tasks(ttl_s=10) >= 1

    db.expire_all()
    rt2 = await db.get(RunnerTask, rt_id)
    dev2 = await db.get(DevTask, dev_id)
    assert rt2.status == "failed"
    assert rt2.error == lease.STALE_TASK_ERROR
    assert rt2.finished_at is not None
    assert dev2.status == "failed"
    assert "租约超时" in dev2.error
    assert lease.get(rt_id) is None


async def test_sweep_keeps_fresh_lease_and_seeds_grace_for_unknown(db):
    data = await _seed_dev_task(db)
    rt_id = data["rt"].id
    lease.touch(rt_id, now=time.monotonic())
    assert await lease.sweep_stale_tasks(ttl_s=10) == 0

    # 无租约记录的存量任务（如 api 重启）：首次扫描只登记宽限起点，不立即判死
    lease.reset()
    assert await lease.sweep_stale_tasks(ttl_s=10) == 0
    db.expire_all()
    assert (await db.get(RunnerTask, rt_id)).status == "running"
    assert lease.get(rt_id) is not None

    # 宽限期过后仍无续约才收尾
    assert await lease.sweep_stale_tasks(ttl_s=10, now=time.monotonic() + 11) >= 1
    db.expire_all()
    assert (await db.get(RunnerTask, rt_id)).status == "failed"


async def test_sweep_skips_dead_node_and_requeue_takes_over(db):
    data = await _seed_dev_task(db, heartbeat_age_minutes=10)
    rt_id = data["rt"].id
    lease.touch(rt_id, now=time.monotonic() - 100)
    assert await lease.sweep_stale_tasks(ttl_s=10) == 0
    db.expire_all()
    assert (await db.get(RunnerTask, rt_id)).status == "running"

    # 节点心跳离线的任务交给 requeue_dead_nodes 回队，不判失败
    assert await requeue_dead_nodes() >= 1
    db.expire_all()
    assert (await db.get(RunnerTask, rt_id)).status == "queued"


async def test_state_and_events_touch_lease(admin_client, db, client):
    r = await admin_client.post(
        "/api/runner-nodes", json={"name": f"lease-state-{uuid.uuid4().hex[:8]}"}
    )
    assert r.status_code == 200, r.text
    node_id, token = r.json()["id"], r.json()["token"]
    node = await db.get(RunnerNode, node_id)
    node.last_heartbeat = utcnow()
    data = await _seed_dev_task(db)
    rt = data["rt"]
    rt.runner_id = node_id
    rt.runner_boot_id = "boot"
    await db.commit()

    async with await _runner_client(client, token) as rc:
        lease.touch(rt.id, now=1.0)
        resp = await rc.get(f"/api/runner/tasks/{rt.id}/state")
        assert resp.status_code == 200, resp.text
        assert lease.get(rt.id) > 1.0

        lease.touch(rt.id, now=1.0)
        resp = await rc.post(f"/api/runner/tasks/{rt.id}/events", json={"events": []})
        assert resp.status_code == 200, resp.text
        assert lease.get(rt.id) > 1.0


async def test_duplicate_result_and_late_failed_do_not_rewrite_terminal(admin_client, db, client):
    r = await admin_client.post(
        "/api/runner-nodes", json={"name": f"lease-result-{uuid.uuid4().hex[:8]}"}
    )
    assert r.status_code == 200, r.text
    node_id, token = r.json()["id"], r.json()["token"]
    data = await _seed_dev_task(db)
    req_id = data["req"].id
    rt = RunnerTask(
        type="plan_turn",
        status="claimed",
        runner_id=node_id,
        runner_boot_id="boot",
        requirement_id=req_id,
        payload={"requirement_id": req_id, "mode": "plan"},
    )
    db.add(rt)
    await db.commit()

    async with await _runner_client(client, token) as rc:
        url = f"/api/runner/tasks/{rt.id}/result"
        r1 = await rc.post(url, json={"status": "done", "data": {"text": "方案正文"}})
        r2 = await rc.post(url, json={"status": "done", "data": {"text": "方案正文"}})
        r3 = await rc.post(url, json={"status": "failed", "error": "迟到的失败"})
        assert [x.status_code for x in (r1, r2, r3)] == [200, 200, 200]

    rid = rt.id
    db.expire_all()
    rt2 = await db.get(RunnerTask, rid)
    assert rt2.status == "done"
    assert rt2.error is None
    msgs = list(
        (await db.scalars(select(PlanMessage).where(PlanMessage.requirement_id == req_id))).all()
    )
    assert len(msgs) == 1
    assert "方案正文" in msgs[0].content
