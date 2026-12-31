"""系统编辑权限：管理员与系统/技术/测试负责人可改，非负责人 403。"""

from __future__ import annotations

import uuid

import pytest
from conftest import login_as


@pytest.fixture(autouse=True)
def _fake_gitlab_refs(monkeypatch):
    from vega.gitlab import GitlabClient

    async def fake_branches(self, client, project_id):
        return [
            {"name": n}
            for n in ("master", "main", "develop", "release", "nightly", "hotfix", "release/2026", "v1.0")
        ]

    async def fake_tags(self, client, project_id):
        return [{"name": "v1.0"}, {"name": "v2.0"}]

    monkeypatch.setattr(GitlabClient, "list_branches", fake_branches)
    monkeypatch.setattr(GitlabClient, "list_tags", fake_tags)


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
            "dev_base_branch": "release",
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
    assert row["dev_base_branch"] == "release"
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


async def test_preview_config_env_masked_for_non_editors(admin_client, client, db, seeded):
    """系统 preview_config 可能含业务密钥：无编辑权限者只见 env 键名（值 ***），编辑者仍拿原值。"""
    group_id = seeded["group"].id
    owner_tok, owner = await _login_new(client, db, "cfg-owner")
    outsider_tok, outsider = await _login_new(client, db, "cfg-outsider")
    cfg = {
        "frontend": {
            "cmd": "pnpm dev --host 0.0.0.0 --port 5173",
            "port": 5173,
            "health_path": "/",
            "env": {"API_KEY": "secret-front", "PUBLIC_FLAG": "1"},
            "headers": {"Authorization": "Bearer sec-tok", "X-Token": "x"},
            "cookies": "SESSION=raw-cookie",
        },
        "backend": {
            "cmd": "uvicorn app.main:app --port 8000",
            "port": 8000,
            "env": {"DB_PASSWORD": "pw"},
            "cookies": {"SID": "back-cookie"},
        },
        "test_cmd": "pytest -q",
    }
    r = await admin_client.post(
        "/api/systems",
        json=_new_system(group_id, owner_person_ids=[owner.id], preview_config=cfg),
    )
    assert r.status_code == 200, r.text
    created = r.json()
    sid = created["id"]
    # 管理员（可编辑）创建返回原值
    assert created["can_edit"] is True
    assert created["preview_config"]["frontend"]["env"]["API_KEY"] == "secret-front"

    # 系统负责人可编辑 → 原值
    row_owner = await _system_row(client, _auth(owner_tok), group_id, sid)
    assert row_owner["can_edit"] is True
    assert row_owner["preview_config"]["frontend"]["env"] == {
        "API_KEY": "secret-front",
        "PUBLIC_FLAG": "1",
    }
    assert row_owner["preview_config"]["backend"]["env"] == {"DB_PASSWORD": "pw"}
    assert row_owner["preview_config"]["frontend"]["headers"]["Authorization"] == "Bearer sec-tok"
    assert row_owner["preview_config"]["frontend"]["cookies"] == "SESSION=raw-cookie"

    # 无编辑权限 → env/headers/cookies 值遮盖、键名与其它字段保留
    row_out = await _system_row(client, _auth(outsider_tok), group_id, sid)
    assert row_out["can_edit"] is False
    pc = row_out["preview_config"]
    assert set(pc["frontend"]["env"].keys()) == {"API_KEY", "PUBLIC_FLAG"}
    assert all(v == "***" for v in pc["frontend"]["env"].values())
    assert pc["frontend"]["cmd"] == cfg["frontend"]["cmd"]
    assert pc["frontend"]["port"] == 5173
    assert pc["frontend"]["headers"] == {"Authorization": "***", "X-Token": "***"}
    assert pc["frontend"]["cookies"] == "***"
    assert pc["backend"]["env"] == {"DB_PASSWORD": "***"}
    assert pc["backend"]["cookies"] == {"SID": "***"}
    assert pc["test_cmd"] == "pytest -q"

    # 遮盖是深拷贝，不改数据库/其他调用方的原值
    row_owner_again = await _system_row(client, _auth(owner_tok), group_id, sid)
    assert row_owner_again["preview_config"]["frontend"]["env"]["API_KEY"] == "secret-front"
    # 无编辑权限仍不能 PUT
    r = await client.put(
        f"/api/systems/{sid}",
        json={"preview_config": {"frontend": {"env": {"API_KEY": "hacked"}}}},
        headers=_auth(outsider_tok),
    )
    assert r.status_code == 403
