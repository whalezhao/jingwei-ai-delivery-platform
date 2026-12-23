"""方案评审抽屉：主动停止、停止后重试、进度字段与事件摘要。"""

from __future__ import annotations

from datetime import timedelta

import httpx

from conftest import login_as


async def _login(client, db, seeded):
    from vega.models import Person

    token, _ = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    return await db.get(Person, seeded["person"].id)


async def _ready_req(client, seeded, title):
    r = await client.post(
        "/api/requirements", json={"system_id": seeded["project"].id, "title": title}
    )
    assert r.status_code == 200, r.text
    req_id = r.json()["id"]
    assert (await client.post(f"/api/requirements/{req_id}/claim")).status_code == 200
    r = await client.post(f"/api/requirements/{req_id}/docs/from-ai", json={"content": "# 需求\n"})
    assert r.status_code == 200, r.text
    doc_id = r.json()["id"]
    assert (await client.post(f"/api/requirements/{req_id}/docs/{doc_id}/finalize")).status_code == 200
    r = await client.post(f"/api/requirements/{req_id}/plan-versions", json={"content": "# 方案\n"})
    assert r.status_code == 200, r.text
    return req_id, r.json()["id"]


async def _runner_node(admin_client, db, name):
    r = await admin_client.post("/api/runner-nodes", json={"name": name})
    assert r.status_code == 200, r.text
    return r.json()["id"], r.json()["token"]


async def test_stop_review_permissions_idempotent_and_retry(client, db, seeded):
    from vega.models import RunnerTask

    await _login(client, db, seeded)
    req_id, vid = await _ready_req(client, seeded, "停止方案评审")
    r = await client.post(
        f"/api/requirements/{req_id}/plan/review", json={"plan_version_id": vid, "mode": "egm"}
    )
    assert r.status_code == 200, r.text
    rev = r.json()
    assert rev["status"] == "running" and rev["mode"] == "egm"
    assert rev["progress"]["phase"] == "queued"
    review_id, task_id = rev["id"], rev["runner_task_id"]

    # 非认领人不可停止，但可读评审列表与事件
    outsider_token, _ = await login_as(client, db, f"outsider-{seeded['person'].id}")
    async with httpx.AsyncClient(
        transport=client._transport,
        base_url="http://api.test",
        headers={"Authorization": f"Bearer {outsider_token}"},
    ) as oc:
        rr = await oc.post(f"/api/requirements/{req_id}/plan/reviews/{review_id}/cancel")
        assert rr.status_code == 403
        assert (await oc.get(f"/api/requirements/{req_id}/plan/reviews")).status_code == 200
        assert (
            await oc.get(f"/api/requirements/{req_id}/plan/reviews/{review_id}/events")
        ).status_code == 200

    assert (
        await client.post(f"/api/requirements/{req_id}/plan/reviews/999999/cancel")
    ).status_code == 404

    rr = await client.post(f"/api/requirements/{req_id}/plan/reviews/{review_id}/cancel")
    assert rr.status_code == 200, rr.text
    stopped = rr.json()
    assert stopped["status"] == "cancelled"
    assert stopped["progress"]["phase"] == "cancelled"
    assert stopped["progress"]["stalled"] is False
    task = await db.get(RunnerTask, task_id)
    await db.refresh(task)
    assert task.status == "cancelled" and task.error == "用户取消评审" and task.finished_at is not None

    # 幂等：重复停止不报错、不改变终态
    rr2 = await client.post(f"/api/requirements/{req_id}/plan/reviews/{review_id}/cancel")
    assert rr2.status_code == 200 and rr2.json()["status"] == "cancelled"

    # 停止后可对同版本同 mode 重试，生成新评审，旧评审保持 cancelled
    r3 = await client.post(
        f"/api/requirements/{req_id}/plan/review", json={"plan_version_id": vid, "mode": "egm"}
    )
    assert r3.status_code == 200, r3.text
    new = r3.json()
    assert new["id"] != review_id and new["status"] == "running" and new["mode"] == "egm"
    rows = (await client.get(f"/api/requirements/{req_id}/plan/reviews")).json()
    by_id = {x["id"]: x for x in rows}
    assert by_id[review_id]["status"] == "cancelled"
    assert by_id[new["id"]]["status"] == "running"
    # 停旧评审的幂等调用不会误伤新评审
    assert (
        await client.post(f"/api/requirements/{req_id}/plan/reviews/{review_id}/cancel")
    ).status_code == 200
    rows = {x["id"]: x for x in (await client.get(f"/api/requirements/{req_id}/plan/reviews")).json()}
    assert rows[new["id"]]["status"] == "running"
    assert (
        await client.post(f"/api/requirements/{req_id}/plan/reviews/{new['id']}/cancel")
    ).status_code == 200


async def test_cancelled_review_ignores_late_runner_result(client, admin_client, db, seeded):
    from vega.models import PlanReview, RunnerTask

    me = await _login(client, db, seeded)
    req_id, vid = await _ready_req(client, seeded, "停止后忽略迟到结果")
    r = await client.post(f"/api/requirements/{req_id}/plan/review", json={"plan_version_id": vid})
    rev = r.json()
    review_id, task_id = rev["id"], rev["runner_task_id"]
    node_id, token = await _runner_node(admin_client, db, f"stop-node-{me.id}")
    task = await db.get(RunnerTask, task_id)
    task.runner_id = node_id
    task.status = "running"
    await db.commit()

    assert (
        await client.post(f"/api/requirements/{req_id}/plan/reviews/{review_id}/cancel")
    ).status_code == 200

    async with httpx.AsyncClient(
        transport=client._transport,
        base_url="http://api.test",
        headers={"Authorization": f"Bearer {token}"},
    ) as rc:
        rr = await rc.post(
            f"/api/runner/tasks/{task_id}/result",
            json={"status": "done", "data": {"status": "reviewed", "report_md": "## 结论\n通过"}},
        )
        assert rr.status_code == 200, rr.text

    row = await db.get(PlanReview, review_id)
    await db.refresh(row)
    await db.refresh(task)
    assert row.status == "cancelled" and not row.report_md
    assert task.status == "cancelled"


async def test_review_progress_and_event_summaries(client, admin_client, db, seeded):
    from sqlalchemy import select

    from vega.models import PlanEvent, PlanReview, RunnerNode, RunnerTask, utcnow

    me = await _login(client, db, seeded)
    req_id, vid = await _ready_req(client, seeded, "评审进度")
    rev = (
        await client.post(f"/api/requirements/{req_id}/plan/review", json={"plan_version_id": vid})
    ).json()
    review_id, task_id = rev["id"], rev["runner_task_id"]
    assert rev["progress"]["events_count"] == 0
    assert rev["progress"]["last_event"] is None

    node_id, _ = await _runner_node(admin_client, db, f"progress-node-{me.id}")
    task = await db.get(RunnerTask, task_id)
    task.runner_id = node_id
    task.status = "claimed"
    task.claimed_at = utcnow() - timedelta(seconds=75)
    node = await db.get(RunnerNode, node_id)
    node.last_heartbeat = utcnow()
    now = utcnow()
    db.add_all(
        [
            PlanEvent(
                requirement_id=req_id,
                runner_task_id=task_id,
                seq=1,
                kind="thinking",
                payload={"text": "先读需求文档"},
                created_at=now - timedelta(seconds=30),
            ),
            PlanEvent(
                requirement_id=req_id,
                runner_task_id=task_id,
                seq=2,
                kind="tool_use",
                payload={"name": "Read", "input": '{"file_path":"PLAN.md"}'},
                created_at=now - timedelta(seconds=20),
            ),
            PlanEvent(
                requirement_id=req_id,
                runner_task_id=task_id,
                seq=3,
                kind="tool_result",
                payload={"content": "ok", "is_error": False},
                created_at=now - timedelta(seconds=10),
            ),
        ]
    )
    await db.commit()

    got = (await client.get(f"/api/requirements/{req_id}/plan/reviews")).json()[0]
    p = got["progress"]
    assert got["status"] == "running"
    assert p["phase"] == "running" and p["task_status"] == "claimed"
    assert p["events_count"] == 3 and p["tool_calls"] == 1
    assert p["runner_online"] is True and p["stalled"] is False
    assert p["elapsed_seconds"] >= 75
    assert p["last_event"]["kind"] == "tool_result"
    assert p["last_activity_at"] is not None

    ev = (await client.get(f"/api/requirements/{req_id}/plan/reviews/{review_id}/events")).json()
    assert ev["review_id"] == review_id and ev["status"] == "running"
    assert [e["seq"] for e in ev["events"]] == [1, 2, 3]
    assert ev["events"][1]["tool"] == "Read" and "PLAN.md" in ev["events"][1]["text"]
    limited = (
        await client.get(f"/api/requirements/{req_id}/plan/reviews/{review_id}/events?limit=2")
    ).json()
    assert [e["seq"] for e in limited["events"]] == [2, 3]
    assert (
        await client.get(f"/api/requirements/{req_id}/plan/reviews/999999/events")
    ).status_code == 404

    # 长时间无新事件 → stalled
    evs = (
        await db.scalars(select(PlanEvent).where(PlanEvent.runner_task_id == task_id))
    ).all()
    for e in evs:
        e.created_at = utcnow() - timedelta(seconds=600)
    await db.commit()
    p = (await client.get(f"/api/requirements/{req_id}/plan/reviews")).json()[0]["progress"]
    assert p["phase"] == "stalled" and p["stalled"] is True
    assert p["stalled_for_seconds"] >= 590

    # 心跳超时 → stalled 且 runner_online=False
    rev_ev = await db.scalar(
        select(PlanEvent).where(PlanEvent.runner_task_id == task_id, PlanEvent.seq == 3)
    )
    rev_ev.created_at = utcnow()
    node.last_heartbeat = utcnow() - timedelta(seconds=300)
    await db.commit()
    p = (await client.get(f"/api/requirements/{req_id}/plan/reviews")).json()[0]["progress"]
    assert p["runner_online"] is False and p["stalled"] is True

    # 终态 done：phase 跟随评审状态，不再报 stalled
    review = await db.get(PlanReview, review_id)
    task.status = "done"
    task.finished_at = utcnow()
    review.status = "done"
    review.updated_at = utcnow()
    await db.commit()
    p = (await client.get(f"/api/requirements/{req_id}/plan/reviews")).json()[0]["progress"]
    assert p["phase"] == "done" and p["stalled"] is False
    assert p["last_event"]["kind"] == "tool_result"
