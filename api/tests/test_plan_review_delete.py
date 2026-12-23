"""方案评审删除：权限、状态门禁、跨需求 404、保留 runner_task 审计与 SSE 通知。"""

from __future__ import annotations

import uuid

import httpx
from conftest import login_as
from sqlalchemy import select

from vega.bus import bus
from vega.models import PlanReview, RunnerTask


async def _login(client, db, seeded):
    token, _ = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    return token


async def _ready_req(client, seeded, title):
    r = await client.post(
        "/api/requirements",
        json={"system_id": seeded["project"].id, "title": f"{title}-{uuid.uuid4().hex[:6]}"},
    )
    assert r.status_code == 200, r.text
    req_id = r.json()["id"]
    assert (await client.post(f"/api/requirements/{req_id}/claim")).status_code == 200
    r = await client.post(f"/api/requirements/{req_id}/docs/from-ai", json={"content": "# 需求\n"})
    assert r.status_code == 200, r.text
    assert (
        await client.post(f"/api/requirements/{req_id}/docs/{r.json()['id']}/finalize")
    ).status_code == 200
    r = await client.post(f"/api/requirements/{req_id}/plan-versions", json={"content": "# 方案\n"})
    assert r.status_code == 200, r.text
    return req_id, r.json()["id"]


async def _post_review(client, req_id: int, vid: int, mode: str = "light"):
    r = await client.post(
        f"/api/requirements/{req_id}/plan/review", json={"plan_version_id": vid, "mode": mode}
    )
    assert r.status_code == 200, r.text
    return r.json()


async def test_delete_review_permissions_running_audit_and_sse(client, db, seeded):
    await _login(client, db, seeded)
    req_id, vid = await _ready_req(client, seeded, "删除评审")
    rev = await _post_review(client, req_id, vid)
    review_id, task_id = rev["id"], rev["runner_task_id"]
    assert rev["status"] == "running"

    # 运行中禁止删除，提示先停止，评审行与任务都还在
    r = await client.delete(f"/api/requirements/{req_id}/plan/reviews/{review_id}")
    assert r.status_code == 400
    assert "评审进行中" in r.json()["detail"]
    row = await db.get(PlanReview, review_id)
    await db.refresh(row)
    assert row is not None and row.status == "running"
    assert await db.get(RunnerTask, task_id) is not None

    # 非认领人（且非管理员）不可删除
    outsider_token, _ = await login_as(client, db, f"outsider-{seeded['person'].id}")
    async with httpx.AsyncClient(
        transport=client._transport,
        base_url="http://api.test",
        headers={"Authorization": f"Bearer {outsider_token}"},
    ) as oc:
        rr = await oc.delete(f"/api/requirements/{req_id}/plan/reviews/{review_id}")
        assert rr.status_code == 403
    row = await db.get(PlanReview, review_id)
    await db.refresh(row)
    assert row is not None

    # 不存在 / 跨需求 → 404
    assert (
        await client.delete(f"/api/requirements/{req_id}/plan/reviews/999999")
    ).status_code == 404
    other_req, other_vid = await _ready_req(client, seeded, "别的需求")
    other_rev = await _post_review(client, other_req, other_vid)
    r = await client.delete(
        f"/api/requirements/{req_id}/plan/reviews/{other_rev['id']}"
    )
    assert r.status_code == 404
    assert await db.get(PlanReview, other_rev["id"]) is not None

    # 先停止（cancelled）再删除：成功、发 SSE、只删评审行，runner_task 保留
    assert (
        await client.post(f"/api/requirements/{req_id}/plan/reviews/{review_id}/cancel")
    ).status_code == 200
    q = bus.subscribe(req_id)
    try:
        r = await client.delete(f"/api/requirements/{req_id}/plan/reviews/{review_id}")
        assert r.status_code == 200, r.text
        assert r.json() == {"ok": True}
        ev = q.get_nowait()
        assert ev["type"] == "plan_review_deleted"
        assert ev["review_id"] == review_id
    finally:
        bus.unsubscribe(req_id, q)

    db.expire_all()
    assert await db.get(PlanReview, review_id) is None
    task = await db.get(RunnerTask, task_id)
    assert task is not None and task.status == "cancelled" and task.error == "用户取消评审"

    # 列表里消失；重复删除 404（幂等语义由 404 表达）
    rows = (await client.get(f"/api/requirements/{req_id}/plan/reviews")).json()
    assert review_id not in {x["id"] for x in rows}
    assert (
        await client.delete(f"/api/requirements/{req_id}/plan/reviews/{review_id}")
    ).status_code == 404

    # 其它需求未被误伤
    rows_other = (await client.get(f"/api/requirements/{other_req}/plan/reviews")).json()
    assert other_rev["id"] in {x["id"] for x in rows_other}


async def test_delete_terminal_reviews_by_claimant_and_admin(client, admin_client, db, seeded):
    await _login(client, db, seeded)
    req_id, vid = await _ready_req(client, seeded, "删除终态评审")

    # 直接落不同终态的评审行（无关联任务也可删）
    rows = {}
    for status in ("done", "failed", "incomplete"):
        review = PlanReview(
            requirement_id=req_id,
            plan_version_id=vid,
            status=status,
            report_md="报告",
            findings=[],
        )
        db.add(review)
        await db.flush()
        rows[status] = review.id
    await db.commit()

    # 认领人删 done / failed
    for status in ("done", "failed"):
        r = await client.delete(f"/api/requirements/{req_id}/plan/reviews/{rows[status]}")
        assert r.status_code == 200, r.text
        db.expire_all()
        assert await db.get(PlanReview, rows[status]) is None

    # 管理员可删其余终态（含 incomplete）
    r = await admin_client.delete(
        f"/api/requirements/{req_id}/plan/reviews/{rows['incomplete']}"
    )
    assert r.status_code == 200, r.text
    db.expire_all()
    assert await db.get(PlanReview, rows["incomplete"]) is None

    # 管理员也不能删 running
    running = await _post_review(client, req_id, vid, mode="egm")
    r = await admin_client.delete(
        f"/api/requirements/{req_id}/plan/reviews/{running['id']}"
    )
    assert r.status_code == 400
    db.expire_all()
    assert await db.get(PlanReview, running["id"]) is not None
    # 收尾：避免统计查询干扰其它测试
    await client.post(f"/api/requirements/{req_id}/plan/reviews/{running['id']}/cancel")
    remaining = list(
        await db.scalars(select(PlanReview).where(PlanReview.requirement_id == req_id))
    )
    assert [x.id for x in remaining] == [running["id"]]
