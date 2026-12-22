"""系统编辑权限：管理员与系统/技术/测试负责人可改，非负责人 403。"""

from __future__ import annotations

import uuid

from conftest import login_as


def _new_system(group_id: int, **extra) -> dict:
    return {
        "group_id": group_id,
        "gitlab_project_id": uuid.uuid4().int % 5_000_000 + 3_000_000,
        "path": f"team/permission-{uuid.uuid4().hex[:6]}",
        "name": f"权限系统-{uuid.uuid4().hex[:6]}",
        "code_prefix": "perm",
        **extra,
    }


async def _login_new(client, db, prefix: str):
    token, person = await login_as(client, db, f"{prefix}-{uuid.uuid4().hex[:6]}")
    return token, person


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _system_row(api_client, headers, group_id: int, system_id: int) -> dict:
    r = await api_client.get(f"/api/systems?group_id={group_id}", headers=headers)
    assert r.status_code == 200, r.text
    return next(x for x in r.json() if x["id"] == system_id)


async def test_system_edit_permissions_for_roles(admin_client, client, db, seeded):
    group_id = seeded["group"].id
    lead_tok, lead = await _login_new(client, db, "lead")
    owner_tok, owner = await _login_new(client, db, "owner")
    qa_tok, qa = await _login_new(client, db, "qa")
    outsider_tok, outsider = await _login_new(client, db, "outsider")
    extra_tok, extra = await _login_new(client, db, "extra")

    r = await admin_client.post(
        "/api/systems",
        json=_new_system(
            group_id,
            tech_lead_person_ids=[lead.id],
            owner_person_ids=[owner.id],
            qa_owner_person_ids=[qa.id],
        ),
    )
    assert r.status_code == 200, r.text
    system = r.json()
    sid = system["id"]
    assert system["can_edit"] is True

    # 管理员可改
    r = await admin_client.put(f"/api/systems/{sid}", json={"name": "admin-renamed"})
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "admin-renamed"

    # 无关普通用户 / 非负责人不可改
    r = await client.put(
        f"/api/systems/{sid}", json={"name": "hacked"}, headers=_auth(outsider_tok)
    )
    assert r.status_code == 403

    # 列表按登录人返回 can_edit
    for tok in (lead_tok, owner_tok, qa_tok):
        assert (await _system_row(client, _auth(tok), group_id, sid))["can_edit"] is True
    assert (await _system_row(client, _auth(outsider_tok), group_id, sid))["can_edit"] is False
    r = await admin_client.get(f"/api/systems?group_id={group_id}")
    assert all(x["can_edit"] for x in r.json())

    # 技术负责人：改分支、前缀、审计/放行规则并持久化
    r = await client.put(
        f"/api/systems/{sid}",
        json={
            "name": "lead-renamed",
            "default_branch": "main",
            "dev_base_branch": "develop",
            "mr_target_branch": "release",
            "code_prefix": "lv",
            "audit_prefixes": ["api/"],
            "auto_approve_prefixes": ["docs/", ""],
        },
        headers=_auth(lead_tok),
    )
    assert r.status_code == 200, r.text
    assert r.json()["can_edit"] is True
    row = await _system_row(admin_client, {}, group_id, sid)
    assert row["name"] == "lead-renamed"
    assert row["default_branch"] == "main"
    assert row["dev_base_branch"] == "develop"
    assert row["mr_target_branch"] == "release"
    assert row["code_prefix"] == "LV"
    assert row["audit_prefixes"] == ["api/"]
    assert row["auto_approve_prefixes"] == ["docs/", ""]

    # 系统负责人：改部署/AM 配置与负责人集合（新增的负责人立即生效）
    r = await client.put(
        f"/api/systems/{sid}",
        json={
            "deploy_env_map": [{"gitlab": "test", "qa": "测试环境"}],
            "deploy_refs": ["release"],
            "am_team_id": "team-x",
            "am_agent_id": "agent-y",
            "owner_person_ids": [owner.id, outsider.id],
        },
        headers=_auth(owner_tok),
    )
    assert r.status_code == 200, r.text
    assert r.json()["owner_person_ids"] == [owner.id, outsider.id]
    assert r.json()["can_edit"] is True
    row = await _system_row(admin_client, {}, group_id, sid)
    assert row["deploy_env_map"] == [{"gitlab": "test", "qa": "测试环境"}]
    assert row["deploy_refs"] == ["release"]
    assert row["am_team_id"] == "team-x"
    assert row["am_agent_id"] == "agent-y"
    assert (await _system_row(client, _auth(outsider_tok), group_id, sid))["can_edit"] is True
    r = await client.put(
        f"/api/systems/{sid}", json={"name": "by-new-owner"}, headers=_auth(outsider_tok)
    )
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "by-new-owner"

    # 测试负责人：改字段与测试负责人集合（新增的测试负责人立即生效）
    r = await client.put(
        f"/api/systems/{sid}",
        json={
            "path": "team/qa-renamed",
            "qa_owner_person_ids": [qa.id, extra.id],
        },
        headers=_auth(qa_tok),
    )
    assert r.status_code == 200, r.text
    assert r.json()["path"] == "team/qa-renamed"
    assert r.json()["qa_owner_person_ids"] == [qa.id, extra.id]
    assert (await _system_row(client, _auth(extra_tok), group_id, sid))["can_edit"] is True
    r = await client.put(
        f"/api/systems/{sid}", json={"name": "by-qa-owner"}, headers=_auth(extra_tok)
    )
    assert r.status_code == 200, r.text

    # 负责人把自己移出集合后立即失去编辑权限
    r = await client.put(
        f"/api/systems/{sid}", json={"owner_person_ids": [outsider.id]}, headers=_auth(owner_tok)
    )
    assert r.status_code == 200, r.text
    assert r.json()["can_edit"] is False
    r = await client.put(
        f"/api/systems/{sid}", json={"name": "should-403"}, headers=_auth(owner_tok)
    )
    assert r.status_code == 403


async def test_system_create_and_delete_still_admin_only(admin_client, client, db, seeded):
    group_id = seeded["group"].id
    tok, person = await _login_new(client, db, "owner-create")

    # 创建系统仍是管理员专属
    r = await client.post(
        "/api/systems",
        json=_new_system(group_id, owner_person_ids=[person.id]),
        headers=_auth(tok),
    )
    assert r.status_code == 403

    r = await admin_client.post(
        "/api/systems", json=_new_system(group_id, owner_person_ids=[person.id])
    )
    assert r.status_code == 200, r.text
    sid = r.json()["id"]

    # 系统负责人可编辑但不能删除
    r = await client.put(
        f"/api/systems/{sid}", json={"name": "owner-edit"}, headers=_auth(tok)
    )
    assert r.status_code == 200, r.text
    r = await client.delete(f"/api/systems/{sid}", headers=_auth(tok))
    assert r.status_code == 403
