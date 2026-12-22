"""组织模型：项目（顶层）↔ 研发组 ↔ 系统；个人多 GitLab 账号与组内账号选择。"""

from __future__ import annotations

from sqlalchemy import select

from vega.config import get_settings
from vega.crypto import decrypt
from vega.gitlab import GitlabClient
from vega.models import GroupMember, Person, PersonGitlabAccount


async def test_project_crud_and_group_binding(admin_client, db, seeded):
    name = f"项目-{seeded['group'].id}"
    r = await admin_client.post(
        "/api/projects",
        json={"name": name, "code": "PRJ", "leader_person_ids": [seeded["person"].id]},
    )
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    assert r.json()["leader_person_ids"] == [seeded["person"].id]

    # 同名拒绝
    r = await admin_client.post("/api/projects", json={"name": name})
    assert r.status_code == 400

    # 研发组挂项目后，组输出带项目名；项目此时不能删
    r = await admin_client.put(
        f"/api/groups/{seeded['group'].id}",
        json={"project_id": pid, "gitlab_bot_username": "vega-bot"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["project_id"] == pid and r.json()["project_name"] == name
    assert r.json()["gitlab_bot_username"] == "vega-bot"
    r = await admin_client.delete(f"/api/projects/{pid}")
    assert r.status_code == 400

    # 解绑后可删
    r = await admin_client.put(f"/api/groups/{seeded['group'].id}", json={"project_id": None})
    assert r.status_code == 200 and r.json()["project_id"] is None
    assert (await admin_client.delete(f"/api/projects/{pid}")).status_code == 200


async def test_person_accounts_and_member_selection(admin_client, db, seeded, monkeypatch):
    pid = seeded["person"].id
    gid = seeded["group"].id

    async def fake_whoami(self, client):
        return {"id": 7001, "username": "zhangsan-2", "name": "张三2", "email": "zs2@test.cn"}

    monkeypatch.setattr(GitlabClient, "whoami", fake_whoami)

    r = await admin_client.post(
        f"/api/people/{pid}/gitlab-accounts",
        json={"base_url": "http://gitlab.test", "token": "gl-personal"},
    )
    assert r.status_code == 200, r.text
    acc_id = r.json()["id"]
    assert r.json()["username"] == "zhangsan-2" and r.json()["has_token"] is True

    # 同一实例同一 GitLab 用户重复添加是幂等更新，不新建
    r = await admin_client.post(
        f"/api/people/{pid}/gitlab-accounts",
        json={"base_url": "http://gitlab.test/", "token": "gl-personal-2"},
    )
    assert r.status_code == 200 and r.json()["id"] == acc_id
    from sqlalchemy import select

    rows = (await db.scalars(select(PersonGitlabAccount))).all()
    assert len([x for x in rows if x.person_id == pid and x.username == "zhangsan-2"]) == 1

    # 组内选择该账号
    r = await admin_client.put(
        f"/api/groups/{gid}/members/{pid}/account", json={"gitlab_account_id": acc_id}
    )
    assert r.status_code == 200 and r.json()["gitlab_account_id"] == acc_id
    members = (await admin_client.get(f"/api/groups/{gid}/members")).json()
    me = next(m for m in members if m["person_id"] == pid)
    assert acc_id in [a["id"] for a in me["gitlab_accounts"]]
    assert me["gitlab_account_username"] == "zhangsan-2"

    # 别的成员的账号不能选
    other = Person(name="李四", username=f"lisi-org-{pid}")
    db.add(other)
    await db.flush()
    db.add(GroupMember(group_id=gid, person_id=other.id))
    await db.commit()
    r = await admin_client.put(
        f"/api/groups/{gid}/members/{other.id}/account", json={"gitlab_account_id": acc_id}
    )
    assert r.status_code == 404

    # 非本组 GitLab 实例的账号不能选
    acc = await db.get(PersonGitlabAccount, acc_id)
    acc.base_url = "http://other.git"
    await db.commit()
    r = await admin_client.put(
        f"/api/groups/{gid}/members/{pid}/account", json={"gitlab_account_id": acc_id}
    )
    assert r.status_code == 400
    acc.base_url = "http://gitlab.test"
    await db.commit()

    # 删除账号时自动解除组内绑定
    r = await admin_client.delete(f"/api/people/{pid}/gitlab-accounts/{acc_id}")
    assert r.status_code == 200
    gm = await db.get(GroupMember, me["id"])
    await db.refresh(gm)
    assert gm.gitlab_account_id is None


async def test_add_gitlab_account_upserts_by_username_when_uid_missing(
    admin_client, db, seeded, monkeypatch
):
    """成员名单自动建档的行（gitlab_user_id 为空）补录 token：按 (base_url, username) 更新，不撞唯一键 500。"""
    pid = seeded["person"].id

    async def fake_whoami(self, client):
        return {"id": 9101, "username": "13793884805", "name": "王克", "email": "wk@test.cn"}

    monkeypatch.setattr(GitlabClient, "whoami", fake_whoami)
    acc = PersonGitlabAccount(
        person_id=pid, base_url="http://gitlab.test", username="13793884805", token_enc=None
    )
    db.add(acc)
    await db.commit()
    acc_id = acc.id

    # 列表接口能容忍 gitlab_user_id 为空
    r = await admin_client.get(f"/api/people/{pid}/gitlab-accounts")
    assert r.status_code == 200, r.text
    assert any(a["id"] == acc_id and a["gitlab_user_id"] is None for a in r.json())

    r = await admin_client.post(
        f"/api/people/{pid}/gitlab-accounts",
        json={"base_url": "http://gitlab.test/", "token": "new-token"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["id"] == acc_id
    assert body["gitlab_user_id"] == 9101 and body["has_token"] is True

    await db.refresh(acc)
    assert acc.gitlab_user_id == 9101
    assert acc.name == "王克" and acc.email == "wk@test.cn"
    assert decrypt(get_settings().secret_key, acc.token_enc) == "new-token"
    rows = (
        await db.scalars(
            select(PersonGitlabAccount).where(PersonGitlabAccount.username == "13793884805")
        )
    ).all()
    assert len(rows) == 1


async def test_add_gitlab_account_conflict_with_other_person(
    admin_client, db, seeded, monkeypatch
):
    """(base_url, username) 或 gitlab_user_id 被他人占用时返回 409，不抢他人记录也不新建。"""
    pid = seeded["person"].id
    other = Person(name="别人", username=f"other-acc-{pid}")
    db.add(other)
    await db.flush()
    db.add(
        PersonGitlabAccount(person_id=other.id, base_url="http://gitlab.test", username="taken-name")
    )
    db.add(
        PersonGitlabAccount(
            person_id=other.id,
            base_url="http://gitlab.test",
            username="renamed-old",
            gitlab_user_id=9202,
        )
    )
    await db.commit()

    async def fake_whoami_same_username(self, client):
        return {"id": 9201, "username": "taken-name", "name": "x", "email": ""}

    monkeypatch.setattr(GitlabClient, "whoami", fake_whoami_same_username)
    r = await admin_client.post(
        f"/api/people/{pid}/gitlab-accounts",
        json={"base_url": "http://gitlab.test", "token": "t"},
    )
    assert r.status_code == 409 and "已属于其他人" in r.json()["detail"]

    # GitLab 侧改了用户名，但 uid 仍属于别人
    async def fake_whoami_same_uid(self, client):
        return {"id": 9202, "username": "renamed-new", "name": "x", "email": ""}

    monkeypatch.setattr(GitlabClient, "whoami", fake_whoami_same_uid)
    r = await admin_client.post(
        f"/api/people/{pid}/gitlab-accounts",
        json={"base_url": "http://gitlab.test", "token": "t"},
    )
    assert r.status_code == 409 and "已属于其他人" in r.json()["detail"]

    rows = (
        await db.scalars(select(PersonGitlabAccount).where(PersonGitlabAccount.person_id == other.id))
    ).all()
    assert {a.username for a in rows} == {"taken-name", "renamed-old"}
    assert all(a.token_enc is None for a in rows)
    mine = (
        await db.scalars(
            select(PersonGitlabAccount).where(
                PersonGitlabAccount.person_id == pid,
                PersonGitlabAccount.username.in_(["taken-name", "renamed-new"]),
            )
        )
    ).all()
    assert mine == []


async def test_non_admin_can_manage_only_own_gitlab_accounts(
    admin_client, client, db, seeded, monkeypatch
):
    """非管理员本人可增删查自己的 GitLab 账号；对他人一律 403。"""
    import uuid

    from conftest import login_as

    suffix = uuid.uuid4().hex[:6]
    tok, me = await login_as(client, db, f"self-{suffix}")
    other = Person(name="他人", username=f"other-{suffix}", gitlab_username=f"other-{suffix}")
    db.add(other)
    await db.commit()
    headers = {"Authorization": f"Bearer {tok}"}

    async def fake_whoami(self, client):
        return {"id": 7301, "username": f"self-{suffix}", "name": "自己", "email": ""}

    monkeypatch.setattr(GitlabClient, "whoami", fake_whoami)

    r = await client.get(f"/api/people/{me.id}/gitlab-accounts", headers=headers)
    assert r.status_code == 200, r.text
    r = await client.post(
        f"/api/people/{me.id}/gitlab-accounts",
        json={"base_url": "http://gitlab.test", "token": "t"},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    acc_id = r.json()["id"]
    r = await client.get(f"/api/people/{me.id}/gitlab-accounts", headers=headers)
    assert [a["id"] for a in r.json()] == [acc_id]
    r = await client.delete(f"/api/people/{me.id}/gitlab-accounts/{acc_id}", headers=headers)
    assert r.status_code == 200, r.text

    other_acc = PersonGitlabAccount(
        person_id=other.id, base_url="http://gitlab.test", username=f"other-{suffix}"
    )
    db.add(other_acc)
    await db.commit()
    r = await client.get(f"/api/people/{other.id}/gitlab-accounts", headers=headers)
    assert r.status_code == 403
    r = await client.post(
        f"/api/people/{other.id}/gitlab-accounts",
        json={"base_url": "http://gitlab.test", "token": "t"},
        headers=headers,
    )
    assert r.status_code == 403
    r = await client.delete(
        f"/api/people/{other.id}/gitlab-accounts/{other_acc.id}", headers=headers
    )
    assert r.status_code == 403
    # 不能走自己的路径删他人的账号
    r = await client.delete(
        f"/api/people/{me.id}/gitlab-accounts/{other_acc.id}", headers=headers
    )
    assert r.status_code == 404