"""研发体系角色：认领门禁（未定稿只能产品、定稿后只能开发）、定稿交接、认领后详情仅认领人可见。"""

from __future__ import annotations

import httpx

from conftest import login_as

from vega.main import app
from vega.models import Person, Requirement


async def _mk_req(client, db, seeded, title: str = "角色需求") -> int:
    token, _ = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    r = await client.post("/api/requirements", json={"system_id": seeded["project"].id, "title": title})
    assert r.status_code == 200, r.text
    return r.json()["id"]


async def _add_member(db, group_id: int, name: str, roles: list[str], password: str = "pw"):
    """造一个该研发组成员（认领还要求组成员），带指定角色。"""
    from vega.auth import hash_password
    from vega.models import GroupMember

    p = Person(
        name=name, username=name, gitlab_username=name, roles=roles, password_hash=hash_password(password)
    )
    db.add(p)
    await db.flush()
    db.add(GroupMember(group_id=group_id, person_id=p.id))
    await db.commit()
    return p


async def _as(client, db, username: str):
    token, person = await login_as(client, db, username)
    client.headers["Authorization"] = f"Bearer {token}"
    return person


async def test_claim_requires_product_before_doc(client, db, seeded):
    """需求文档未定稿：产品能认领，开发不能。"""
    req_id = await _mk_req(client, db, seeded)
    gid = seeded["group"].id

    await _add_member(db, gid, "dev-only", ["dev"])
    await _as(client, db, "dev-only")
    r = await client.post(f"/api/requirements/{req_id}/claim")
    assert r.status_code == 403 and "产品" in r.json()["detail"]

    await _add_member(db, gid, "pm-only", ["pm"])
    await _as(client, db, "pm-only")
    assert (await client.post(f"/api/requirements/{req_id}/claim")).status_code == 403

    await _add_member(db, gid, "prod-only", ["product"])
    await _as(client, db, "prod-only")
    r = await client.post(f"/api/requirements/{req_id}/claim")
    assert r.status_code == 200 and r.json()["status"] == "claimed"


async def test_finalize_hands_over_and_dev_reclaims(client, db, seeded):
    """产品定稿文档 → 认领权交还池子、留痕提出人 → 开发重新认领；产品此后只读可见但不能对话。"""
    req_id = await _mk_req(client, db, seeded)
    gid = seeded["group"].id
    product = await _add_member(db, gid, "handover-pm", ["product"])
    product_id = product.id
    await _add_member(db, gid, "handover-dev", ["dev"])

    await _as(client, db, "handover-pm")
    assert (await client.post(f"/api/requirements/{req_id}/claim")).status_code == 200
    doc = (await client.post(f"/api/requirements/{req_id}/docs/from-ai", json={"content": "# 需求"})).json()
    r = await client.post(f"/api/requirements/{req_id}/docs/{doc['id']}/finalize")
    assert r.status_code == 200, r.text

    db.expire_all()
    row = await db.get(Requirement, req_id)
    assert row.status == "pool" and row.claimant_id is None and row.proposer_id == product_id

    # 产品仍可只读查看详情/文档/对话，但不能对话
    assert (await client.get(f"/api/requirements/{req_id}")).status_code == 200
    assert (await client.get(f"/api/requirements/{req_id}/docs")).status_code == 200
    assert (await client.get(f"/api/requirements/{req_id}/plan/messages")).status_code == 200
    r = await client.post(f"/api/requirements/{req_id}/plan/messages", json={"content": "hi"})
    assert r.status_code == 403 and "只有认领人可对话" in r.json()["detail"]
    listed = {r["id"]: r for r in (await client.get("/api/requirements")).json()}
    assert listed[req_id]["can_open"] is True
    assert listed[req_id]["proposer_name"] == "handover-pm" and listed[req_id]["claimant_name"] is None

    # 产品（单角色）不能再认领已定稿的需求
    r = await client.post(f"/api/requirements/{req_id}/claim")
    assert r.status_code == 403 and "开发" in r.json()["detail"]

    # 开发能认领，随后产品仍可只读、不能对话，开发能打开
    await _as(client, db, "handover-dev")
    r = await client.post(f"/api/requirements/{req_id}/claim")
    assert r.status_code == 200 and r.json()["status"] == "claimed"
    assert (await client.get(f"/api/requirements/{req_id}")).status_code == 200
    listed = {r["id"]: r for r in (await client.get("/api/requirements")).json()}
    assert listed[req_id]["claimant_name"] == "handover-dev"

    await _as(client, db, "handover-pm")
    assert (await client.get(f"/api/requirements/{req_id}")).status_code == 200
    r = await client.post(f"/api/requirements/{req_id}/plan/messages", json={"content": "hi"})
    assert r.status_code == 403 and "只有认领人可对话" in r.json()["detail"]


async def test_first_upload_finalizes_and_hands_over(client, db, seeded):
    """第一版上传即定稿：同一次请求里就完成交接，不留「有定稿文档但认领人是产品」的中间态。"""
    import io

    req_id = await _mk_req(client, db, seeded)
    product = await _add_member(db, seeded["group"].id, "upload-pm", ["product"])
    product_id = product.id
    await _as(client, db, "upload-pm")
    assert (await client.post(f"/api/requirements/{req_id}/claim")).status_code == 200

    r = await client.post(
        f"/api/requirements/{req_id}/docs",
        files={"file": ("原型.md", io.BytesIO(b"# \xe9\x9c\x80\xe6\xb1\x82"), "text/markdown")},
    )
    assert r.status_code == 200 and r.json()["is_final"] is True

    db.expire_all()
    row = await db.get(Requirement, req_id)
    assert row.status == "pool" and row.claimant_id is None and row.proposer_id == product_id


async def test_claimed_req_read_only_for_non_claimant(client, db, seeded):
    """被认领后详情/文档/方案/对话对所有人只读可见；对话与其他写操作仍只认认领人，管理员不受限。"""
    req_id = await _mk_req(client, db, seeded)
    free = await _mk_req(client, db, seeded, "池中可看")
    await _add_member(db, seeded["group"].id, "owner-pm", ["product"])
    await _add_member(db, seeded["group"].id, "peeker", ["product", "dev"])

    owner = await _as(client, db, "owner-pm")
    assert (await client.post(f"/api/requirements/{req_id}/claim")).status_code == 200
    doc = (await client.post(f"/api/requirements/{req_id}/docs/from-ai", json={"content": "# 需求"})).json()
    assert (await client.get(f"/api/requirements/{req_id}")).status_code == 200
    assert (await client.get(f"/api/requirements/{req_id}/docs/{doc['id']}")).status_code == 200

    # 已确认 / 已上线且由 owner 认领的需求：分别验证建任务与 Bug 反馈的权限
    confirmed_id = await _mk_req(client, db, seeded, "已确认需求")
    confirmed = await db.get(Requirement, confirmed_id)
    confirmed.status = "confirmed"
    confirmed.claimant_id = owner.id
    online_id = await _mk_req(client, db, seeded, "已上线需求")
    online = await db.get(Requirement, online_id)
    online.status = "online"
    online.claimant_id = owner.id
    await db.commit()

    await _as(client, db, "peeker")
    # 只读全部放开
    for path in (
        f"/api/requirements/{req_id}",
        f"/api/requirements/{req_id}/docs",
        f"/api/requirements/{req_id}/docs/{doc['id']}",
        f"/api/requirements/{req_id}/docs/{doc['id']}/download",
        f"/api/requirements/{req_id}/plan/messages",
        f"/api/requirements/{req_id}/plan-versions",
        f"/api/requirements/{req_id}/plan/reviews",
        f"/api/requirements/{req_id}/bug-rounds",
    ):
        r = await client.get(path)
        assert r.status_code == 200, (path, r.status_code, r.text)
    listed = {x["id"]: x for x in (await client.get("/api/requirements")).json()}
    assert listed[req_id]["can_open"] is True
    assert listed[free]["can_open"] is True

    # 对话仍只认认领人
    r = await client.post(f"/api/requirements/{req_id}/plan/messages", json={"content": "hi"})
    assert r.status_code == 403 and "只有认领人可对话" in r.json()["detail"]

    # 其他写操作仍只认认领人
    files = {"file": ("x.md", b"# x", "text/markdown")}
    denied = [
        ("PUT", f"/api/requirements/{req_id}", {"json": {"title": "改名"}}),
        ("PUT", f"/api/requirements/{req_id}/tags", {"json": {"tags": ["v1"]}}),
        ("DELETE", f"/api/requirements/{req_id}", {}),
        ("POST", f"/api/requirements/{req_id}/docs", {"files": files}),
        ("POST", f"/api/requirements/{req_id}/docs/from-ai", {"json": {"content": "# x"}}),
        ("POST", f"/api/requirements/{req_id}/docs/{doc['id']}/finalize", {}),
        ("POST", f"/api/requirements/{req_id}/docs/{doc['id']}/unfinalize", {}),
        ("DELETE", f"/api/requirements/{req_id}/docs/{doc['id']}", {}),
        ("POST", f"/api/requirements/{req_id}/plan-versions", {"json": {"content": "# 方案"}}),
        ("POST", f"/api/requirements/{req_id}/plan-versions/999/finalize", {}),
        ("POST", f"/api/requirements/{req_id}/plan/attachments", {"files": files}),
        ("POST", f"/api/requirements/{req_id}/plan/review", {"json": {"mode": "light"}}),
        ("POST", f"/api/requirements/{req_id}/plan/stop", {}),
        ("POST", f"/api/requirements/{req_id}/plan/clear", {"json": {"mode": "requirement"}}),
        ("POST", f"/api/requirements/{confirmed_id}/tasks", {"json": {}}),
        ("POST", f"/api/requirements/{online_id}/bug-feedback", {"json": {"content": "有 bug"}}),
    ]
    for method, path, kw in denied:
        r = await client.request(method, path, **kw)
        assert r.status_code == 403, (method, path, r.status_code, r.text)

    # 池中未认领的需求谁都能看（不看就没法认领）
    assert (await client.get(f"/api/requirements/{free}")).status_code == 200

    # 管理员不受限
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://api.test") as ac:
        r = await ac.post("/api/auth/login", json={"username": "admin", "password": "admin-pass"})
        ac.headers["Authorization"] = f"Bearer {r.json()['token']}"
        assert (await ac.get(f"/api/requirements/{req_id}")).status_code == 200
        assert (await ac.get(f"/api/requirements/{online_id}")).status_code == 200


async def test_upload_doc_needs_claimant_once_claimed(client, db, seeded):
    """池中可直接上传（录需求的用法），被认领或已移交之后只能认领人传。"""
    import io

    req_id = await _mk_req(client, db, seeded)
    await _add_member(db, seeded["group"].id, "upload-owner", ["product"])
    await _add_member(db, seeded["group"].id, "upload-peeker", ["product", "dev"])

    files = {"file": ("原型.md", io.BytesIO(b"# x"), "text/markdown")}
    await _as(client, db, "upload-peeker")
    assert (await client.post(f"/api/requirements/{req_id}/docs", files=files)).status_code == 200

    # 已被他人认领：拒绝
    req_id2 = await _mk_req(client, db, seeded, "认领后不许旁人传")
    await _as(client, db, "upload-owner")
    assert (await client.post(f"/api/requirements/{req_id2}/claim")).status_code == 200
    await _as(client, db, "upload-peeker")
    r = await client.post(f"/api/requirements/{req_id2}/docs", files=files)
    assert r.status_code == 403 and "认领人" in r.json()["detail"]


async def test_unfinalize_returns_claim_to_proposer(client, db, seeded):
    """撤回定稿把认领权还给提出人：需求讨论本来就是产品那一段。"""
    req_id = await _mk_req(client, db, seeded)
    await _add_member(db, seeded["group"].id, "rollback-pm", ["product"])

    product = await _as(client, db, "rollback-pm")
    product_id = product.id
    assert (await client.post(f"/api/requirements/{req_id}/claim")).status_code == 200
    doc = (await client.post(f"/api/requirements/{req_id}/docs/from-ai", json={"content": "# 需求"})).json()
    assert (await client.post(f"/api/requirements/{req_id}/docs/{doc['id']}/finalize")).status_code == 200

    r = await client.post(f"/api/requirements/{req_id}/docs/{doc['id']}/unfinalize")
    assert r.status_code == 200, r.text
    db.expire_all()
    row = await db.get(Requirement, req_id)
    assert row.claimant_id == product_id and row.proposer_id is None and row.status == "claimed"
    assert (await client.get(f"/api/requirements/{req_id}")).status_code == 200


async def test_roles_update_and_admin_fields_locked(admin_client, client, db):
    """角色可由本人修改并持久化；管理员字段非管理员仍不可改。登录返回角色供前端判断认领资格。"""
    r = await admin_client.post(
        "/api/people", json={"name": "角色甲", "gitlab_username": "role-a", "password": "pw", "roles": ["product", "dev", "dev"]}
    )
    assert r.status_code == 200, r.text
    assert r.json()["roles"] == ["product", "dev"]  # 去重保序

    token, _ = await login_as(client, db, "role-a", "pw")
    client.headers["Authorization"] = f"Bearer {token}"
    r = await client.post("/api/auth/login", json={"username": "role-a", "password": "pw"})
    assert r.json()["roles"] == ["product", "dev"]

    pid = (await client.get("/api/people")).json()
    me = next(p for p in pid if p["gitlab_username"] == "role-a")

    # 非管理员改自己的角色：200 且落库，重新登录拿到新角色
    r = await client.put(f"/api/people/{me['id']}", json={"roles": ["pm", "dev"]})
    assert r.status_code == 200, r.text
    assert r.json()["roles"] == ["pm", "dev"]
    db.expire_all()
    assert (await db.get(Person, me["id"])).roles == ["pm", "dev"]
    r = await client.post("/api/auth/login", json={"username": "role-a", "password": "pw"})
    assert r.json()["roles"] == ["pm", "dev"]

    # 回传原样不算修改（前端提交整份表单）
    assert (await client.put(f"/api/people/{me['id']}", json={"name": "角色甲", "roles": ["pm", "dev"]})).status_code == 200

    # 管理员字段仍只有管理员能改
    for payload in (
        {"is_admin": True},
        {"username": "hacked"},
        {"gitlab_username": "hacked"},
        {"octo_uid": "hacked"},
        {"password": "newpw"},
    ):
        assert (await client.put(f"/api/people/{me['id']}", json=payload)).status_code == 403
    db.expire_all()
    row = await db.get(Person, me["id"])
    assert row.is_admin is False and row.username == "role-a" and row.gitlab_username == "role-a"

    # 非法角色值挡在写库前
    assert (await admin_client.put(f"/api/people/{me['id']}", json={"roles": ["boss"]})).status_code == 422