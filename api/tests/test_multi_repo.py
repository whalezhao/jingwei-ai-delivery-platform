"""多仓需求：关联仓校验、方案下发多仓、定稿按仓建任务、MR/部署按任务所属仓归属。"""

from __future__ import annotations

import uuid
from datetime import timedelta

from conftest import login_as
from sqlalchemy import select

from vega import deploy
from vega.models import (
    DeployEvent,
    DevGroup,
    DevTask,
    Requirement,
    RequirementSystem,
    RunnerTask,
    System,
    utcnow,
)


async def test_startup_migration_is_idempotent_and_backfills(tmp_path):
    """老库（dev_task 没有 system_id、没有 requirement_system 行）启动两次都得能用。"""
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    from vega.db import Base, _migrate_multi_repo

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/old.db")
    async with engine.begin() as conn:
        # 改造前的表：create_all 不会给已有表加列，正好留下 system_id 缺失的状态
        await conn.execute(text("CREATE TABLE dev_system (id INTEGER PRIMARY KEY)"))
        await conn.execute(text("CREATE TABLE requirement (id INTEGER PRIMARY KEY, system_id INTEGER)"))
        await conn.execute(
            text("CREATE TABLE dev_task (id INTEGER PRIMARY KEY, requirement_id INTEGER)")
        )
        await conn.execute(text("INSERT INTO dev_system (id) VALUES (7)"))
        await conn.execute(text("INSERT INTO requirement (id, system_id) VALUES (1, 7)"))
        # 系统已被删的历史需求：迁移跳过（PG 上会撞外键）
        await conn.execute(text("INSERT INTO requirement (id, system_id) VALUES (2, 99)"))
        await conn.execute(text("INSERT INTO dev_task (id, requirement_id) VALUES (1, 1)"))
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_migrate_multi_repo)

    async with engine.begin() as conn:
        cols = (await conn.execute(text("PRAGMA table_info(dev_task)"))).all()
        assert "system_id" in [c[1] for c in cols]
        assert (await conn.execute(text("SELECT system_id FROM dev_task WHERE id = 1"))).scalar() == 7
        rows = (
            await conn.execute(text("SELECT requirement_id, system_id, role FROM requirement_system"))
        ).all()
        assert rows == [(1, 7, "primary")]
        # 重复启动：不报错、不重复插
        await conn.run_sync(_migrate_multi_repo)
        again = (
            await conn.execute(text("SELECT COUNT(*) FROM requirement_system WHERE requirement_id = 1"))
        ).scalar()
        assert again == 1
    await engine.dispose()


async def _add_system(
    db,
    group: DevGroup,
    *,
    path: str = "team/svc2",
    name: str = "svc2",
    prefix: str = "SVC2",
    am_team_id: str | None = None,
    group_id: int | None = None,
) -> System:
    s = System(
        group_id=group_id or group.id,
        gitlab_project_id=uuid.uuid4().int % 100000,
        path=path,
        name=name,
        code_prefix=prefix,
        default_branch="main",
        mr_target_branch="main",
        am_team_id=am_team_id,
    )
    db.add(s)
    await db.flush()
    return s


async def _as_person(client, db, seeded):
    token, person = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    return person


async def _drain_runner_tasks(db, req_id: int) -> None:
    """别把排队的 plan/dev 任务留给后面的 /runner/next 用例。"""
    for t in (
        await db.scalars(select(RunnerTask).where(RunnerTask.requirement_id == req_id))
    ).all():
        t.status = "done"
    await db.commit()


async def test_create_lists_and_filters_by_related_system(client, db, seeded):
    await _as_person(client, db, seeded)
    svc = await _add_system(db, seeded["group"])
    await db.commit()

    r = await client.post(
        "/api/requirements",
        json={"system_id": seeded["project"].id, "title": "跨仓需求", "system_ids": [svc.id]},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    req_id = body["id"]
    assert body["system_id"] == seeded["project"].id
    assert body["system_ids"] == [svc.id]
    assert [(s["id"], s["role"]) for s in body["systems"]] == [
        (seeded["project"].id, "primary"),
        (svc.id, "related"),
    ]
    assert body["plan_coverage"] == []

    # 关联仓视角也能筛到主仓不在它名下的需求
    listed = (await client.get("/api/requirements", params={"system_id": svc.id})).json()
    assert req_id in [x["id"] for x in listed]
    # 主仓视角同样命中
    listed = (await client.get("/api/requirements", params={"system_id": seeded["project"].id})).json()
    assert req_id in [x["id"] for x in listed]

    # 编辑：不传 system_ids 时保持关联；显式传空列表则清空关联
    r = await client.put(f"/api/requirements/{req_id}", json={"title": "跨仓需求改"})
    assert r.status_code == 200, r.text
    assert r.json()["system_ids"] == [svc.id]
    r = await client.put(f"/api/requirements/{req_id}", json={"system_ids": []})
    assert r.status_code == 200, r.text
    assert r.json()["system_ids"] == []
    assert [s["role"] for s in r.json()["systems"]] == ["primary"]


async def test_related_system_must_share_group_and_am_team(client, db, seeded):
    await _as_person(client, db, seeded)
    other_group = DevGroup(name=f"other-{uuid.uuid4().hex[:6]}", am_team_id="team-x")
    db.add(other_group)
    await db.flush()
    cross = await _add_system(db, seeded["group"], group_id=other_group.id, path="other/repo")
    other_team = await _add_system(db, seeded["group"], path="team/other", am_team_id="team-2")
    await db.commit()

    r = await client.post(
        "/api/requirements",
        json={"system_id": seeded["project"].id, "title": "跨组", "system_ids": [cross.id]},
    )
    assert r.status_code == 400 and "不在同一研发组" in r.text

    r = await client.post(
        "/api/requirements",
        json={"system_id": seeded["project"].id, "title": "跨团队", "system_ids": [other_team.id]},
    )
    assert r.status_code == 400 and "AM 团队" in r.text


async def test_related_system_uses_group_effective_am_team(client, db, seeded):
    """主系统没配 am_team 时按研发组兜底；关联系统显式配了同组 am_team 仍可关联（需求 20 → 系统 63）。"""
    await _as_person(client, db, seeded)
    file_center = await _add_system(
        db,
        seeded["group"],
        path="team/file-center",
        name="file-center",
        prefix="FILE",
        am_team_id="team-1",
    )
    await db.commit()

    r = await client.post(
        "/api/requirements",
        json={"system_id": seeded["project"].id, "title": "同组兜底团队", "system_ids": [file_center.id]},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["system_ids"] == [file_center.id]
    req_id = body["id"]

    # 编辑同样按有效 AM 团队校验
    r = await client.put(f"/api/requirements/{req_id}", json={"system_ids": [file_center.id]})
    assert r.status_code == 200, r.text
    assert r.json()["system_ids"] == [file_center.id]

    # 显式配了不同团队的系统仍拒绝
    other_team = await _add_system(
        db, seeded["group"], path="team/file-center-other", name="file-center-other", am_team_id="team-2"
    )
    await db.commit()
    r = await client.put(f"/api/requirements/{req_id}", json={"system_ids": [other_team.id]})
    assert r.status_code == 400 and "AM 团队" in r.text


async def test_plan_payload_carries_all_repos(client, db, seeded):
    await _as_person(client, db, seeded)
    svc = await _add_system(db, seeded["group"])
    await db.commit()
    r = await client.post(
        "/api/requirements",
        json={"system_id": seeded["project"].id, "title": "多仓方案", "system_ids": [svc.id]},
    )
    req_id = r.json()["id"]
    assert (await client.post(f"/api/requirements/{req_id}/claim")).status_code == 200
    r = await client.post(f"/api/requirements/{req_id}/plan/messages", json={"content": "出个方案"})
    assert r.status_code == 200, r.text

    task = await db.scalar(
        select(RunnerTask)
        .where(RunnerTask.requirement_id == req_id)
        .order_by(RunnerTask.id.desc())
        .limit(1)
    )
    payload = task.payload
    assert [x["system_id"] for x in payload["repos"]] == [seeded["project"].id, svc.id]
    assert [x["role"] for x in payload["repos"]] == ["primary", "related"]
    assert payload["repos"][1]["git_http_url"] == "http://gitlab.test/team/svc2.git"
    assert payload["repos"][1]["default_branch"] == "main"
    # 顶层仍是主仓：旧 runner 只认这两个字段
    assert payload["git_http_url"] == "http://gitlab.test/team/repo.git"
    assert payload["default_branch"] == "master"
    await _drain_runner_tasks(db, req_id)


async def test_plan_coverage_before_finalize(client, db, seeded):
    """定稿前 plan_md 为空：覆盖提示要从最新 PlanVersion / assistant 方案消息回退。"""
    from vega.models import PlanMessage, PlanVersion

    await _as_person(client, db, seeded)
    svc = await _add_system(db, seeded["group"])
    await db.commit()
    r = await client.post(
        "/api/requirements",
        json={"system_id": seeded["project"].id, "title": "定稿前覆盖", "system_ids": [svc.id]},
    )
    req_id = r.json()["id"]

    async def coverage() -> dict[int, bool]:
        detail = (await client.get(f"/api/requirements/{req_id}")).json()
        return {c["system_id"]: c["covered"] for c in detail["plan_coverage"]}

    # 还没有任何方案内容 → 不给提示
    assert await coverage() == {}

    # assistant 方案消息里的方案块写了两个仓 → 都算覆盖
    text = (
        "方案如下\n<!-- vega:plan:begin -->\n"
        "## 改动点（按仓库）\n### team/repo\n- a\n### team/svc2\n- b\n"
        "<!-- vega:plan:end -->\n"
    )
    db.add(PlanMessage(requirement_id=req_id, role="assistant", content=text, mode="plan"))
    await db.commit()
    assert await coverage() == {seeded["project"].id: True, svc.id: True}

    # 列表接口也走同一回退，不是只有详情页有提示
    listed = {x["id"]: x for x in (await client.get("/api/requirements")).json()}
    assert {c["system_id"]: c["covered"] for c in listed[req_id]["plan_coverage"]} == {
        seeded["project"].id: True,
        svc.id: True,
    }

    # 有 PlanVersion 时优先用版本内容：只写了主仓 → 关联仓未覆盖
    db.add(
        PlanVersion(
            requirement_id=req_id,
            version=1,
            content="## 改动点（按仓库）\n### team/repo\n- a\n",
        )
    )
    await db.commit()
    assert await coverage() == {seeded["project"].id: True, svc.id: False}


async def _finalize(client, db, req_id: int, content: str) -> dict:
    from sqlalchemy import func

    from vega.models import PlanVersion

    nxt = (
        await db.scalar(select(func.max(PlanVersion.version)).where(PlanVersion.requirement_id == req_id))
        or 0
    ) + 1
    version = PlanVersion(requirement_id=req_id, version=nxt, content=content)
    db.add(version)
    await db.commit()
    r = await client.post(f"/api/requirements/{req_id}/plan-versions/{version.id}/finalize")
    assert r.status_code == 200, r.text
    return r.json()


async def test_finalize_creates_one_task_per_repo(client, db, seeded):
    person = await _as_person(client, db, seeded)
    svc = await _add_system(db, seeded["group"])
    await db.commit()
    r = await client.post(
        "/api/requirements",
        json={"system_id": seeded["project"].id, "title": "按仓出任务", "system_ids": [svc.id]},
    )
    req_id = r.json()["id"]
    await client.post(f"/api/requirements/{req_id}/claim")
    plan = "## 改动点（按仓库）\n### team/repo\n- a\n### team/svc2\n- b\n\n## 接口契约\n- 无\n"
    body = await _finalize(client, db, req_id, plan)
    assert [c["covered"] for c in body["plan_coverage"]] == [True, True]

    tasks = (await client.get("/api/dev-tasks", params={"requirement_id": req_id})).json()
    assert len(tasks) == 2
    by_system = {t["system_id"]: t for t in tasks}
    assert set(by_system) == {seeded["project"].id, svc.id}
    assert by_system[seeded["project"].id]["branch"].startswith("feature/test/")
    assert by_system[svc.id]["branch"].startswith("feature/svc2/")
    assert by_system[svc.id]["system_name"] == "svc2"

    # 已定稿不允许再改关联仓
    r = await client.put(f"/api/requirements/{req_id}", json={"system_ids": []})
    assert r.status_code == 400

    # 手动补任务支持指定关联仓；未关联的仓拒绝
    r = await client.post(f"/api/requirements/{req_id}/tasks", json={"system_id": svc.id})
    assert r.status_code == 200 and r.json()["system_id"] == svc.id
    stranger = await _add_system(db, seeded["group"], path="team/stranger", prefix="STR")
    await db.commit()
    r = await client.post(f"/api/requirements/{req_id}/tasks", json={"system_id": stranger.id})
    assert r.status_code == 400 and "未关联" in r.text

    # 已定稿但未覆盖的仓：plan_coverage 给出未覆盖提示
    req = await db.get(Requirement, req_id)
    req.status = "claimed"
    req.claimant_id = person.id
    await db.commit()
    body = await _finalize(client, db, req_id, "## 改动点（按仓库）\n### team/repo\n- a\n")
    assert {c["system_id"]: c["covered"] for c in body["plan_coverage"]} == {
        seeded["project"].id: True,
        svc.id: False,
    }
    await _drain_runner_tasks(db, req_id)


async def _secret(db, group_id: int) -> str:
    return (await db.get(DevGroup, group_id)).webhook_secret


async def test_webhook_matches_task_of_its_own_repo(client, db, seeded):
    """两个仓的任务 mr_iid 相同：合并事件只收尾「事件所属仓」的那条任务。"""
    person = seeded["person"]
    svc = await _add_system(db, seeded["group"])
    await db.commit()
    req = Requirement(system_id=seeded["project"].id, code="REQ-MULTI-WH", title="多仓MR", status="confirmed")
    db.add(req)
    await db.flush()
    db.add_all(
        [
            RequirementSystem(requirement_id=req.id, system_id=seeded["project"].id, role="primary"),
            RequirementSystem(requirement_id=req.id, system_id=svc.id, role="related"),
            DevTask(
                requirement_id=req.id,
                system_id=seeded["project"].id,
                code="TASK-MULTI-WH-1",
                status="mr_created",
                creator_id=person.id,
                mr_iid=9,
            ),
            DevTask(
                requirement_id=req.id,
                system_id=svc.id,
                code="TASK-MULTI-WH-2",
                status="mr_created",
                creator_id=person.id,
                mr_iid=9,
            ),
        ]
    )
    await db.commit()

    r = await client.post(
        "/webhooks/gitlab",
        json={
            "project": {"id": svc.gitlab_project_id, "path_with_namespace": svc.path},
            "object_attributes": {"iid": 9, "action": "merge", "title": "跨仓"},
        },
        headers={
            "X-Gitlab-Event": "Merge Request Hook",
            "X-Gitlab-Token": await _secret(db, seeded["group"].id),
        },
    )
    assert r.status_code == 200, r.text

    primary = await db.scalar(select(DevTask).where(DevTask.code == "TASK-MULTI-WH-1"))
    related = await db.scalar(select(DevTask).where(DevTask.code == "TASK-MULTI-WH-2"))
    await db.refresh(primary)
    await db.refresh(related)
    assert related.status == "done" and related.merged_at is not None
    assert primary.status == "mr_created"  # 主仓的 MR 还没合并
    await db.refresh(req)
    assert req.status != "online"  # 还有任务没完成


async def test_deploy_triggers_requirement_of_related_repo(db, seeded, monkeypatch):
    """部署的是关联仓，也要反查到「用到这个仓」的在线需求。"""
    person = seeded["person"]
    svc = await _add_system(db, seeded["group"])
    svc.deploy_env_map = [{"gitlab": "test", "qa": "测试环境"}]
    await db.commit()
    req = Requirement(
        system_id=seeded["project"].id,
        code="REQ-MULTI-DEPLOY",
        title="跨仓部署",
        status="online",
        claimant_id=person.id,
    )
    db.add(req)
    await db.flush()
    db.add_all(
        [
            RequirementSystem(requirement_id=req.id, system_id=seeded["project"].id, role="primary"),
            RequirementSystem(requirement_id=req.id, system_id=svc.id, role="related"),
            DevTask(
                requirement_id=req.id,
                system_id=seeded["project"].id,
                code="TASK-MULTI-DEPLOY-1",
                status="done",
                creator_id=person.id,
                merged_at=utcnow() - timedelta(minutes=30),
            ),
        ]
    )
    ev = DeployEvent(
        system_id=svc.id,
        gitlab_project_id=svc.gitlab_project_id,
        environment="test",
        ref=svc.mr_target_branch,
        sha=uuid.uuid4().hex,
        status="success",
        deployed_at=utcnow(),
    )
    db.add(ev)
    await db.commit()
    await db.refresh(ev)

    calls: list[int] = []

    async def fake_qa(requirement_id, environment, deploy_event_id):
        calls.append(requirement_id)
        return "ok", None

    async def fake_notify(*_a, **_k):
        return True

    monkeypatch.setattr(deploy, "call_qa_run", fake_qa)
    monkeypatch.setattr(deploy, "notify", fake_notify)

    result = await deploy.handle_deploy_event(db, ev.id)
    assert result["triggered"] == [req.code]
    assert calls == [req.id]
