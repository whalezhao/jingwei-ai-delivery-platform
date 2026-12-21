import asyncio
import json
import sqlite3
import httpx

from vega.db import sessionmaker
from vega.models import (
    Person, DevGroup, GroupMember, PersonGitlabAccount, System, SystemPM,
)
from vega.auth import hash_password
from vega.crypto import encrypt
from vega.config import get_settings

DB = "/tmp/vega-e2e-view.db"
BASE = "http://127.0.0.1:8180"


async def seed():
    async with sessionmaker()() as db:
        s = get_settings()
        owner = Person(name="认领人甲", username="owner", gitlab_username="owner",
                       gitlab_email="owner@test.cn", password_hash=hash_password("pw"),
                       roles=["product", "dev"])
        viewer = Person(name="旁观者乙", username="viewer", gitlab_username="viewer",
                        gitlab_email="viewer@test.cn", password_hash=hash_password("pw"),
                        roles=["product", "dev"])
        db.add_all([owner, viewer])
        await db.flush()
        group = DevGroup(name="e2e只读组", gitlab_base_url="http://gitlab.test",
                         gitlab_token_enc=encrypt(s.secret_key, "gl-token"),
                         octo_group_no="88888", am_team_id="team-1", webhook_secret="whs-e2e-viewer")
        db.add(group)
        await db.flush()
        for p in (owner, viewer):
            acc = PersonGitlabAccount(person_id=p.id, base_url="http://gitlab.test",
                                      username=p.gitlab_username,
                                      token_enc=encrypt(s.secret_key, "gl-token"))
            db.add(acc)
            await db.flush()
            db.add(GroupMember(group_id=group.id, person_id=p.id,
                               am_agent_id=f"agent-{p.username}", gitlab_account_id=acc.id))
        project = System(group_id=group.id, gitlab_project_id=9901, path="team/view-repo",
                         name="view-repo", code_prefix="VIEW", default_branch="master")
        db.add(project)
        await db.flush()
        db.add(SystemPM(system_id=project.id, person_id=owner.id))
        await db.commit()
        return owner.id, viewer.id, project.id


def login(username, password):
    r = httpx.post(f"{BASE}/api/auth/login", json={"username": username, "password": password})
    r.raise_for_status()
    return r.json()


def main():
    owner_id, viewer_id, sys_id = asyncio.run(seed())
    owner = login("owner", "pw")
    viewer = login("viewer", "pw")
    admin = login("admin", "adminpass")

    h_owner = {"Authorization": f"Bearer {owner['token']}"}
    r = httpx.post(f"{BASE}/api/requirements", headers=h_owner,
                   json={"system_id": sys_id, "title": "只读可见性验证需求",
                         "description": "非认领人可只读查看，仅认领人可与 AI 对话"})
    r.raise_for_status()
    req = r.json()
    req_id = req["id"]
    r = httpx.post(f"{BASE}/api/requirements/{req_id}/claim", headers=h_owner)
    r.raise_for_status()
    r = httpx.post(f"{BASE}/api/requirements/{req_id}/docs", headers=h_owner,
                   files={"file": ("需求文档.md", "# 只读可见性验证需求\n\n定稿需求文档正文。\n".encode(), "text/markdown")})
    r.raise_for_status()
    r = httpx.post(f"{BASE}/api/requirements/{req_id}/plan-versions", headers=h_owner,
                   json={"content": "# 实施方案\n\n这是方案快照正文。\n"})
    r.raise_for_status()

    con = sqlite3.connect(DB)
    con.execute(
        "insert into plan_message (requirement_id, role, content, mode, egm, created_at) values "
        "(?, 'user', ?, 'requirement', 0, datetime('now','-5 minutes')), "
        "(?, 'assistant', ?, 'requirement', 0, datetime('now','-4 minutes')), "
        "(?, 'user', ?, 'plan', 0, datetime('now','-3 minutes')), "
        "(?, 'assistant', ?, 'plan', 0, datetime('now','-2 minutes'))",
        (req_id, "【需求会话标记】请帮我梳理这条需求", req_id, "【需求会话标记】好的，需求要点如下。",
         req_id, "【方案会话标记】请给出实现方案", req_id, "【方案会话标记】方案建议分三步实施。"),
    )
    con.commit()
    con.close()

    # API 层快速断言
    h_viewer = {"Authorization": f"Bearer {viewer['token']}"}
    checks = {}
    for name, path in [
        ("detail", f"/api/requirements/{req_id}"),
        ("docs", f"/api/requirements/{req_id}/docs"),
        ("plan_messages_req", f"/api/requirements/{req_id}/plan/messages?mode=requirement"),
        ("plan_messages_plan", f"/api/requirements/{req_id}/plan/messages?mode=plan"),
        ("plan_versions", f"/api/requirements/{req_id}/plan-versions"),
    ]:
        checks[name] = httpx.get(BASE + path, headers=h_viewer).status_code
    checks["post_message"] = httpx.post(f"{BASE}/api/requirements/{req_id}/plan/messages",
                                        headers=h_viewer, json={"content": "hi", "mode": "requirement"}).status_code
    checks["put_req"] = httpx.put(f"{BASE}/api/requirements/{req_id}", headers=h_viewer,
                                  json={"title": "改名"}).status_code
    checks["delete_doc"] = httpx.delete(f"{BASE}/api/requirements/{req_id}/docs/1", headers=h_viewer).status_code
    print("API checks:", json.dumps(checks, ensure_ascii=False))

    ctx = {
        "req_id": req_id, "req_code": req["code"], "sys_id": sys_id,
        "owner": owner, "viewer": viewer, "admin": admin, "checks": checks,
    }
    with open("/tmp/vega_e2e_ctx.json", "w") as f:
        json.dump(ctx, f, ensure_ascii=False, indent=2)
    print(json.dumps({k: ctx[k] for k in ("req_id", "req_code")}, ensure_ascii=False))


main()
