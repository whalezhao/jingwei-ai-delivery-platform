"""队列：认领互斥 + plan_turn 粘性路由。"""

from __future__ import annotations

import asyncio

from sqlalchemy import delete, select

from vega.db import sessionmaker
from vega.models import Requirement, RunnerNode, RunnerTask
from vega.queue import claim_next, enqueue, requeue_dead_nodes


async def _clear_queue(db):
    # 库是整个 session 共享的：先清掉别的用例漏下的 queued 任务，claim 才可断言
    await db.execute(delete(RunnerTask).where(RunnerTask.status == "queued"))
    await db.commit()


async def _mk_task(db, **payload):
    return await enqueue(
        db,
        type=payload.pop("type", "plan_turn"),
        payload=payload,
        requirement_id=payload.pop("requirement_id", None),
    )


async def test_claim_exclusive_and_fifo(db, seeded):
    await _clear_queue(db)
    r1 = await _mk_task(db, type="dev_task", prompt="t1")
    r2 = await _mk_task(db, type="dev_task", prompt="t2")

    # 两个 runner 并发认领 → 各拿一条、不重复
    a, b = await asyncio.gather(claim_next(seeded["group"].id + 1000, wait_s=1), claim_next(seeded["group"].id + 2000, wait_s=1))
    ids = {a["id"], b["id"]}
    assert ids == {r1.id, r2.id}

    # 队列空 → 长轮询到点返回 None
    assert await claim_next(999, wait_s=0.3) is None


async def test_sticky_routing(db, seeded):
    """带 sticky_runner_id 的任务只有指定 runner 能领。"""
    await _clear_queue(db)
    sticky_runner = seeded["group"].id + 5000
    t = await _mk_task(db, type="plan_turn", sticky_runner_id=sticky_runner, prompt="plan")

    # 其他 runner 领不到（等 0.5s）
    assert await claim_next(sticky_runner + 1, wait_s=0.5) is None
    # 指定 runner 立刻领到
    got = await claim_next(sticky_runner, wait_s=1)
    assert got["id"] == t.id
    assert got["payload"]["sticky_runner_id"] == sticky_runner


async def test_claim_aborts_when_client_dead(db, seeded):
    """客户端断开（alive=False）时长轮询必须放弃，不能把任务抢给死连接（runner 重启孤儿认领）。"""
    await _clear_queue(db)
    t = await _mk_task(db, type="dev_task", prompt="orphan")
    rid = seeded["group"].id + 6000

    async def dead() -> bool:
        return False

    assert await claim_next(rid, wait_s=1, alive=dead) is None
    # 任务必须还在队列里，能被活连接领走
    got = await claim_next(rid, wait_s=1)
    assert got["id"] == t.id


async def test_claim_priority_mr_review_first(db, seeded):
    """mr_review 有时效（MR 开着等结论）：即使后入队也先于先入队的 dev_task 被领。"""
    await _clear_queue(db)
    dev = await _mk_task(db, type="dev_task", prompt="slow-dev")
    plan = await _mk_task(db, type="plan_turn", prompt="plan")
    review = await _mk_task(db, type="mr_review", system_id=1)

    rid = seeded["group"].id + 7000
    first = await claim_next(rid, wait_s=1)
    second = await claim_next(rid + 1, wait_s=1)
    third = await claim_next(rid + 2, wait_s=1)
    assert [first["id"], second["id"], third["id"]] == [review.id, plan.id, dev.id]


async def test_egm_review_no_global_single_flight(db, seeded):
    """egm_review（含轻量评审）不再全实例单并发：多条可同时被不同 runner 认领，且不挡其他类型。"""
    await _clear_queue(db)
    r1 = await _mk_task(db, type="egm_review", review_mode="light")
    r2 = await _mk_task(db, type="egm_review", review_mode="egm")
    r3 = await _mk_task(db, type="egm_review", review_mode="light")
    dev = await _mk_task(db, type="dev_task", prompt="dev")

    rid = seeded["group"].id + 8000
    got = [await claim_next(rid + i, wait_s=1) for i in range(4)]
    assert {g["id"] for g in got} == {r1.id, r2.id, r3.id, dev.id}
    assert sum(1 for g in got if g["type"] == "egm_review") == 3
    assert sum(1 for g in got if g["type"] == "dev_task") == 1


async def test_requeue_dead_nodes(db, seeded):
    """认领节点心跳停了的任务要放回队列；活节点的任务不动。"""
    await _clear_queue(db)
    dead = RunnerNode(name="dead-node", token_hash="x", status="online", last_heartbeat=None)
    db.add(dead)
    await db.flush()
    t = await _mk_task(db, type="dev_task", prompt="zombie")
    # 人为置成已被死节点认领
    await db.execute(
        RunnerTask.__table__.update().where(RunnerTask.id == t.id).values(status="claimed", runner_id=dead.id)
    )
    await db.commit()

    n = await requeue_dead_nodes()
    assert n >= 1
    row = (await db.execute(RunnerTask.__table__.select().where(RunnerTask.id == t.id))).one()
    assert row.status == "queued" and row.runner_id is None


async def test_runner_restart_fails_orphan_tasks(admin_client, db, seeded):
    """同名 runner 重启：上一进程遗留的 running 标 failed，本进程新领的任务不受影响。"""
    await _clear_queue(db)
    r = await admin_client.post("/api/runner-nodes", json={"name": "node-restart"})
    assert r.status_code == 200, r.text
    node_id, token = r.json()["id"], r.json()["token"]

    old = await _mk_task(db, type="plan_turn", session_id="sess-orphan", prompt="被打断的轮次")
    new = await _mk_task(db, type="dev_task", prompt="重启后的任务")
    old_id, new_id = old.id, new.id
    await db.execute(
        RunnerTask.__table__.update()
        .where(RunnerTask.id == old_id)
        .values(status="running", runner_id=node_id, runner_boot_id="boot-old")
    )
    await db.commit()

    headers = {"Authorization": f"Bearer {token}", "X-Runner-Boot": "boot-new"}
    first = await admin_client.get("/api/runner/next", params={"wait": 0}, headers=headers)
    assert first.status_code == 200, first.text
    assert first.json()["task"]["id"] == new_id

    old_row = (await db.execute(RunnerTask.__table__.select().where(RunnerTask.id == old_id))).one()
    assert old_row.status == "failed" and "runner 重启" in old_row.error
    new_row = (await db.execute(RunnerTask.__table__.select().where(RunnerTask.id == new_id))).one()
    assert new_row.status == "claimed" and new_row.runner_boot_id == "boot-new"

    # 再轮询一次：清理是幂等的，不会把本进程刚认领、正在跑的任务当遗留
    again = await admin_client.get("/api/runner/next", params={"wait": 0}, headers=headers)
    assert again.status_code == 200 and again.json()["task"] is None
    new_row = (await db.execute(RunnerTask.__table__.select().where(RunnerTask.id == new_id))).one()
    assert new_row.status == "claimed" and new_row.runner_boot_id == "boot-new"


async def test_runner_boot_migration_is_idempotent(tmp_path):
    """老库 runner_task 没有 runner_boot_id：启动迁移补列，重复执行不报错。"""
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    from vega.db import _migrate_runner_boot

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/old.db")
    async with engine.begin() as conn:
        await conn.execute(text("CREATE TABLE runner_task (id INTEGER PRIMARY KEY)"))
        await conn.run_sync(_migrate_runner_boot)
        await conn.run_sync(_migrate_runner_boot)
        cols = {c[1] for c in (await conn.execute(text("PRAGMA table_info(runner_task)"))).all()}
    await engine.dispose()
    assert "runner_boot_id" in cols


async def test_delete_node_unbinds_sticky(admin_client, db, seeded):
    """删节点必须解绑粘性：sticky 只认已不存在的节点，会话任务会永远卡在 queued。"""
    r = await admin_client.post("/api/runner-nodes", json={"name": "node-del"})
    assert r.status_code == 200, r.text
    node_id = r.json()["id"]

    req = Requirement(
        system_id=seeded["project"].id,
        code="REQ-DEL-1",
        title="删节点",
        status="claimed",
        claimant_id=seeded["person"].id,
        plan_runner_id=node_id,
        req_session_id="sess-req",
        plan_session_id="sess-plan",
    )
    db.add(req)
    await db.commit()

    queued = await _mk_task(db, sticky_runner_id=node_id, prompt="粘住的消息")
    running = await _mk_task(db, sticky_runner_id=node_id, prompt="在跑的任务")
    # commit 会 expire 所有属性；id 先取出来，后面 expire_all 后就不会触发同步懒加载
    qid, rid, req_id = queued.id, running.id, req.id
    await db.execute(
        RunnerTask.__table__.update()
        .where(RunnerTask.id == running.id)
        .values(status="running", runner_id=node_id)
    )
    await db.commit()

    assert (await admin_client.delete(f"/api/runner-nodes/{node_id}")).status_code == 200

    db.expire_all()
    rows = (await db.scalars(select(RunnerTask).where(RunnerTask.id.in_((qid, rid))))).all()
    assert len(rows) == 2
    for t in rows:
        assert "sticky_runner_id" not in t.payload
        assert t.runner_id is None and t.status == "queued"
    fresh = await db.get(Requirement, req_id)
    assert fresh is not None and fresh.plan_runner_id is None
    # 会话在节点本机，节点没了就作废：下一条消息新开会话并带历史
    assert fresh.req_session_id is None and fresh.plan_session_id is None
