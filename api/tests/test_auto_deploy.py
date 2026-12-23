"""系统「是否自动部署」开关（item 316）：关闭后 MR 合并生成虚拟部署，走通终态门槛与测试触发。"""
from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from conftest import login_as
from sqlalchemy import select, text
from test_p5_autoflow import SHA as AF_SHA, FakeGL

from vega import deploy
from vega.autoflow import try_autoflow
from vega.gitlab import GitlabClient
from vega.jobs import deploy_poll, merge_poll
from vega.models import (
    DeployEvent,
    DevTask,
    GitlabEvent,
    MrReview,
    RequirementDoc,
    NotifyLog,
    Requirement,
    RequirementSystem,
    System,
    utcnow,
)
from vega.routers.webhooks import _mark_task_final
from vega.terminal import as_utc, requirement_gate


def _uid() -> str:
    return uuid.uuid4().hex[:8]


async def _ensure_qa_tables(db) -> None:
    await db.execute(text("CREATE TABLE IF NOT EXISTS qa_test_tasks (id TEXT, requirement_id INTEGER)"))
    await db.execute(
        text(
            "CREATE TABLE IF NOT EXISTS qa_run_batches "
            "(id TEXT, task_id TEXT, environment_name TEXT, created_at TEXT)"
        )
    )
    await db.execute(
        text(
            "CREATE TABLE IF NOT EXISTS qa_runs "
            "(id TEXT, batch_id TEXT, status TEXT, total INTEGER, passed INTEGER, failed INTEGER, "
            "failure_kind TEXT, started_at TEXT, ended_at TEXT)"
        )
    )
    await db.commit()


async def _seed_req(db, project, person, *, status="confirmed", task_status="done",
                    merged_at=None, system_id=None, mr_iid=None) -> tuple[Requirement, DevTask]:
    req = Requirement(
        system_id=project.id,
        code=f"REQ-AD-{_uid()}",
        title="自动部署开关",
        status=status,
        req_type="requirement",
        claimant_id=person.id,
    )
    db.add(req)
    await db.flush()
    task = DevTask(
        requirement_id=req.id,
        code=f"TASK-AD-{_uid()}",
        status=task_status,
        creator_id=person.id,
        system_id=system_id or project.id,
        mr_iid=mr_iid,
        merged_at=merged_at,
    )
    db.add(task)
    await db.commit()
    await db.refresh(req)
    await db.refresh(task)
    return req, task


@pytest.fixture
def captured(monkeypatch):
    calls = {"qa": [], "notify": []}

    async def fake_qa(requirement_id, environment, deploy_event_id):
        calls["qa"].append((requirement_id, environment, deploy_event_id))
        return "ok", None

    async def fake_notify(db, group, content, *, reason, mention=None):
        calls["notify"].append({"content": content, "reason": reason})
        return True

    monkeypatch.setattr(deploy, "call_qa_run", fake_qa)
    monkeypatch.setattr(deploy, "notify", fake_notify)
    return calls


@pytest.fixture(autouse=True)
async def _cleanup(db):
    await _ensure_qa_tables(db)
    yield
    for t in (await db.scalars(select(DevTask).where(DevTask.code.like("TASK-AD-%")))).all():
        await db.delete(t)
    ad_req_ids = [r.id for r in (await db.scalars(select(Requirement).where(Requirement.code.like("REQ-AD-%")))).all()]
    if ad_req_ids:
        for rs in (await db.scalars(select(RequirementSystem).where(RequirementSystem.requirement_id.in_(ad_req_ids)))).all():
            await db.delete(rs)
    for r in (await db.scalars(select(Requirement).where(Requirement.code.like("REQ-AD-%")))).all():
        await db.delete(r)
    for e in (await db.scalars(select(DeployEvent).where(DeployEvent.is_virtual.is_(True)))).all():
        await db.delete(e)
    for l in (await db.scalars(select(NotifyLog).where(NotifyLog.content.like("%REQ-AD-%")))).all():
        await db.delete(l)
    for s in (await db.scalars(select(System).where(System.path == "team/auto-deploy-svc"))).all():
        await db.delete(s)
    await db.commit()


async def test_system_auto_deploy_default_and_api_roundtrip(client, admin_client, db, seeded, monkeypatch):
    project = seeded["project"]
    await db.refresh(project)
    assert project.auto_deploy is True

    token, _ = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    rows = (await client.get("/api/systems", params={"group_id": seeded["group"].id})).json()
    mine = next(r for r in rows if r["id"] == project.id)
    assert mine["auto_deploy"] is True

    # update：显式 False 不能因为 falsy 被跳过；切回 True 同样生效
    r = await admin_client.put(f"/api/systems/{project.id}", json={"auto_deploy": False})
    assert r.status_code == 200, r.text
    assert r.json()["auto_deploy"] is False
    await db.refresh(project)
    assert project.auto_deploy is False
    r = await admin_client.put(f"/api/systems/{project.id}", json={"auto_deploy": True})
    assert r.json()["auto_deploy"] is True

    # 省略 auto_deploy 的更新不动原值
    await db.refresh(project)
    project.auto_deploy = False
    await db.commit()
    r = await admin_client.put(f"/api/systems/{project.id}", json={"name": "repo-renamed"})
    assert r.json()["auto_deploy"] is False

    # create：可显式写 False；不传默认 True
    async def noop_validate(*args, **kwargs):
        return None

    monkeypatch.setattr("vega.routers.systems._validate_branch_config", noop_validate)
    base = {
        "group_id": seeded["group"].id,
        "path": "team/auto-deploy-new",
        "name": "ad-new",
        "code_prefix": "ADN",
    }
    r = await admin_client.post("/api/systems", json={**base, "gitlab_project_id": 990001})
    assert r.status_code == 200, r.text
    assert r.json()["auto_deploy"] is True
    r = await admin_client.post(
        "/api/systems", json={**base, "gitlab_project_id": 990002, "auto_deploy": False}
    )
    assert r.status_code == 200, r.text
    assert r.json()["auto_deploy"] is False
    new_ids = [r.json()["id"]]
    from vega.models import System
    for sid in new_ids:
        obj = await db.get(System, sid)
        if obj:
            await db.delete(obj)
    await db.commit()


async def test_create_virtual_deploy_helper_only_when_disabled_and_idempotent(db, seeded):
    project = seeded["project"]
    req, task = await _seed_req(db, project, seeded["person"], task_status="done")
    merged = utcnow()

    # auto_deploy=True（默认）不生成
    assert await deploy.create_virtual_deploy(
        db, task, project, merged_at=merged, merge_sha="a" * 40
    ) is None
    assert (await db.scalars(select(DeployEvent).where(DeployEvent.system_id == project.id))).all() == []

    project.auto_deploy = False
    await db.commit()
    eid = await deploy.create_virtual_deploy(
        db, task, project, merged_at=merged, merge_sha="a" * 40
    )
    assert eid is not None
    ev = await db.get(DeployEvent, eid)
    assert ev.is_virtual is True
    assert ev.environment == "virtual"
    assert ev.status == "success"
    assert ev.sha == "a" * 40
    assert ev.ref == project.mr_target_branch
    from vega.terminal import as_utc
    assert as_utc(ev.deployed_at) == merged

    # 同系统同 sha 幂等；无 merge sha 时回退 virtual-<task.id>
    assert await deploy.create_virtual_deploy(
        db, task, project, merged_at=merged, merge_sha="a" * 40
    ) == eid
    eid2 = await deploy.create_virtual_deploy(db, task, project, merged_at=merged)
    ev2 = await db.get(DeployEvent, eid2)
    assert eid2 != eid and ev2.sha == f"virtual-{task.id}"
    events = (await db.scalars(select(DeployEvent).where(DeployEvent.system_id == project.id))).all()
    assert len(events) == 2


async def test_merge_poll_disabled_system_creates_virtual_deploy_once_and_triggers_qa(
    client, db, seeded, captured, monkeypatch
):
    project = seeded["project"]
    project.auto_deploy = False
    await db.commit()
    req, task = await _seed_req(db, project, seeded["person"], task_status="reviewing", mr_iid=601)
    merge_sha = "c" * 40

    async def fake_mr_detail(self, client, system_id, mr_iid):
        return {
            "state": "merged",
            "merge_commit_sha": merge_sha,
            "updated_at": utcnow().isoformat().replace("+00:00", "Z"),
        }

    monkeypatch.setattr(GitlabClient, "mr_detail", fake_mr_detail)
    await merge_poll(db)

    await db.refresh(task)
    await db.refresh(req)
    assert task.status == "done" and task.merged_at is not None
    events = (await db.scalars(select(DeployEvent).where(DeployEvent.system_id == project.id))).all()
    assert len(events) == 1
    ev = events[0]
    assert ev.is_virtual is True and ev.environment == "virtual"
    assert ev.sha == merge_sha and ev.status == "success"
    assert ev.deployed_at >= task.merged_at
    assert ev.handled_at is not None
    # 无 deploy_env_map 时虚拟部署回退 QA 默认环境，正常触发测试
    assert captured["qa"] == [(req.id, "默认", ev.id)]
    assert req.status == "confirmed"

    # 再轮询一次：任务已 done，不重复生成、不重复触发
    await merge_poll(db)
    assert len((await db.scalars(select(DeployEvent).where(DeployEvent.system_id == project.id))).all()) == 1
    assert captured["qa"] == [(req.id, "默认", ev.id)]


async def test_merge_poll_enabled_system_creates_no_virtual_deploy(
    client, db, seeded, captured, monkeypatch
):
    project = seeded["project"]
    req, task = await _seed_req(db, project, seeded["person"], task_status="reviewing", mr_iid=602)

    async def fake_mr_detail(self, client, system_id, mr_iid):
        return {
            "state": "merged",
            "merge_commit_sha": "d" * 40,
            "updated_at": utcnow().isoformat().replace("+00:00", "Z"),
        }

    monkeypatch.setattr(GitlabClient, "mr_detail", fake_mr_detail)
    await merge_poll(db)
    await db.refresh(task)
    assert task.status == "done"
    assert (await db.scalars(select(DeployEvent).where(DeployEvent.system_id == project.id))).all() == []
    assert captured["qa"] == []


class _MergeGL(FakeGL):
    merge_sha = "e" * 40

    async def merge_mr(self, client, system_id, mr_iid, sha):
        self.calls.append("merge")
        return {"state": "merged", "merge_commit_sha": self.merge_sha}


async def test_autoflow_merge_disabled_system_creates_virtual_deploy(
    client, db, seeded, captured
):
    project = seeded["project"]
    project.auto_deploy = False
    project.auto_approve_prefixes = ["api/"]
    req, task = await _seed_req(db, project, seeded["person"], task_status="mr_created", mr_iid=603)
    review = MrReview(
        system_id=project.id,
        group_id=seeded["group"].id,
        mr_iid=603,
        head_sha=AF_SHA,
        title="feat: virtual",
        changed_files=["api/vega/x.py"],
        verdict="approve",
        gate="",
        commented=True,
        flow_state="",
    )
    db.add(review)
    await db.commit()

    await try_autoflow(db, seeded["group"], project, review, _MergeGL(), None)
    await db.refresh(task)
    await db.refresh(req)
    assert task.status == "done"
    events = (await db.scalars(select(DeployEvent).where(DeployEvent.system_id == project.id))).all()
    assert len(events) == 1
    ev = events[0]
    assert ev.is_virtual is True and ev.sha == _MergeGL.merge_sha
    assert ev.deployed_at >= task.merged_at
    assert captured["qa"] == [(req.id, "默认", ev.id)]
    # 清理本用例的 MrReview（避免影响其它 autoflow 用例）
    await db.delete(review)
    await db.commit()


async def test_webhook_mark_final_disabled_system_returns_virtual_event(
    client, db, seeded, captured
):
    project = seeded["project"]
    project.auto_deploy = False
    await db.commit()
    _, task = await _seed_req(db, project, seeded["person"], task_status="mr_created", mr_iid=604)
    eid = await _mark_task_final(
        db,
        seeded["group"],
        project.gitlab_project_id,
        604,
        merged=True,
        sha="f" * 40,
        merge_sha="1" * 40,
    )
    await db.commit()
    assert eid is not None
    ev = await db.get(DeployEvent, eid)
    assert ev.is_virtual is True and ev.sha == "1" * 40
    await db.refresh(task)
    assert task.status == "done" and task.merged_at is not None
    # 重复事件幂等：任务已 done，返回 None
    assert await _mark_task_final(
        db, seeded["group"], project.gitlab_project_id, 604, merged=True, merge_sha="1" * 40
    ) is None


async def test_virtual_deploy_multi_system_waits_all_deployed_before_qa(
    client, db, seeded, captured
):
    project = seeded["project"]
    project.auto_deploy = False
    svc = System(
        group_id=seeded["group"].id,
        gitlab_project_id=880001,
        path="team/auto-deploy-svc",
        name="ad-svc",
        code_prefix="ADSVC",
        default_branch="master",
        auto_deploy=False,
    )
    db.add(svc)
    await db.commit()
    await db.refresh(svc)

    now = utcnow()
    req, t1 = await _seed_req(
        db, project, seeded["person"], task_status="done", merged_at=now - timedelta(minutes=5)
    )
    t2 = DevTask(
        requirement_id=req.id,
        code=f"TASK-AD-{_uid()}",
        status="done",
        creator_id=seeded["person"].id,
        system_id=svc.id,
        merged_at=now - timedelta(minutes=2),
    )
    db.add(t2)
    db.add(RequirementSystem(requirement_id=req.id, system_id=svc.id, role="related"))
    await db.commit()

    e1 = await deploy.create_virtual_deploy(db, t1, project, merged_at=t1.merged_at)
    assert e1 is not None
    await db.commit()
    res1 = await deploy.handle_deploy_event(db, e1)
    assert res1["skipped"].get("deploy_pending") == [req.code]
    assert captured["qa"] == []

    # 另一个仓（同样不支持自动部署）也合入并生成虚拟部署 → 两仓齐了才触发一次 QA
    e2 = await deploy.create_virtual_deploy(db, t2, svc, merged_at=t2.merged_at)
    assert e2 is not None
    await db.commit()
    res2 = await deploy.handle_deploy_event(db, e2)
    assert res2["triggered"] == [req.code], res2
    assert captured["qa"] == [(req.id, "默认", e2)]


async def test_virtual_deploy_no_qa_task_reaches_terminal(
    client, db, seeded, monkeypatch
):
    project = seeded["project"]
    project.auto_deploy = False
    await db.commit()
    req, task = await _seed_req(
        db, project, seeded["person"], task_status="done", merged_at=utcnow()
    )

    async def fake_qa(requirement_id, environment, deploy_event_id):
        return "skip", "no_cases"

    async def fake_notify(db, group, content, *, reason, mention=None):
        return True

    monkeypatch.setattr(deploy, "call_qa_run", fake_qa)
    monkeypatch.setattr(deploy, "notify", fake_notify)

    eid = await deploy.create_virtual_deploy(db, task, project, merged_at=task.merged_at)
    assert eid is not None
    await db.commit()
    res = await deploy.handle_deploy_event(db, eid)
    assert res["skipped"].get("no_test_task") == [req.code]
    await db.refresh(req)
    assert req.status == "online"  # 无测试任务：部署门槛由虚拟部署满足后直接终态


async def test_workbench_shows_virtual_deploy_for_unmapped_system(client, db, seeded):
    project = seeded["project"]
    project.auto_deploy = False
    project.deploy_env_map = None
    await db.commit()
    token, _ = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"

    merged_at = utcnow() - timedelta(minutes=3)
    req, task = await _seed_req(
        db, project, seeded["person"], task_status="done", merged_at=merged_at
    )
    db.add(
        RequirementDoc(
            requirement_id=req.id,
            filename="需求.md",
            version=1,
            is_final=True,
            content=b"x",
        )
    )
    ev = DeployEvent(
        system_id=project.id,
        gitlab_project_id=project.gitlab_project_id,
        environment="virtual",
        ref=project.mr_target_branch,
        sha="2" * 40,
        status="success",
        deployed_at=merged_at,
        is_virtual=True,
    )
    db.add(ev)
    await db.commit()

    rows = {
        r["id"]: r
        for r in (await client.get("/api/workbench", params={"system_id": project.id})).json()[
            "requirements"
        ]
    }
    row = rows[req.id]
    assert row["deploy_on"] is True
    assert row["deploy"]["virtual"] is True
    assert row["deploy"]["mapped"] is True  # 虚拟部署不提示「环境未映射」
    assert row["deploy"]["environment"] == "virtual"
    assert row["deploy"]["status"] == "success"
    assert row["systems"][0]["deploy_on"] is True
    assert row["systems"][0]["deploy"]["virtual"] is True


async def test_backfill_history_task_creates_virtual_deploy_and_terminal(
    client, db, seeded, monkeypatch
):
    project = seeded["project"]
    project.auto_deploy = False
    await db.commit()
    merged_at = utcnow() - timedelta(minutes=10)
    req, task = await _seed_req(
        db, project, seeded["person"], task_status="done", merged_at=merged_at
    )
    notified = []

    async def fake_qa(requirement_id, environment, deploy_event_id):
        return "skip", "no_cases"

    async def fake_notify(db, group, content, *, reason, mention=None):
        notified.append(reason)
        return True

    monkeypatch.setattr(deploy, "call_qa_run", fake_qa)
    monkeypatch.setattr(deploy, "notify", fake_notify)

    res = await deploy.backfill_virtual_deploys(db, system_ids={project.id})
    assert res == {"created": 1, "handled": 1}
    events = (
        await db.scalars(select(DeployEvent).where(DeployEvent.system_id == project.id))
    ).all()
    assert len(events) == 1
    ev = events[0]
    assert ev.is_virtual is True and ev.environment == "virtual" and ev.status == "success"
    assert ev.sha == f"virtual-{task.id}"
    assert as_utc(ev.deployed_at) == merged_at
    assert ev.handled_at is not None
    await db.refresh(req)
    assert req.status == "online"
    assert deploy.NO_QA_TASK_REASON in notified
    gate = await requirement_gate(db, req)
    assert gate.ready is True and gate.reasons == []

    # 幂等：再跑不新建事件、不重复触发/通知
    again = await deploy.backfill_virtual_deploys(db, system_ids={project.id})
    assert again == {"created": 0, "handled": 0}
    assert len(
        (await db.scalars(select(DeployEvent).where(DeployEvent.system_id == project.id))).all()
    ) == 1
    assert notified.count(deploy.NO_QA_TASK_REASON) == 1


async def test_backfill_skips_existing_virtual_event_for_task(client, db, seeded, captured):
    project = seeded["project"]
    project.auto_deploy = False
    await db.commit()
    _, task = await _seed_req(
        db,
        project,
        seeded["person"],
        task_status="done",
        merged_at=utcnow() - timedelta(minutes=4),
        mr_iid=605,
    )
    existing = await deploy.create_virtual_deploy(
        db, task, project, merged_at=task.merged_at, merge_sha="8" * 40
    )
    await db.commit()

    res = await deploy.backfill_virtual_deploys(db, system_ids={project.id})
    assert res == {"created": 0, "handled": 0}
    events = (
        await db.scalars(select(DeployEvent).where(DeployEvent.system_id == project.id))
    ).all()
    assert [e.id for e in events] == [existing]
    assert captured["qa"] == []


async def test_backfill_skips_auto_deploy_enabled_system(client, db, seeded, captured):
    project = seeded["project"]
    req, task = await _seed_req(
        db,
        project,
        seeded["person"],
        task_status="done",
        merged_at=utcnow() - timedelta(minutes=3),
    )
    res = await deploy.backfill_virtual_deploys(db, system_ids={project.id})
    assert res == {"created": 0, "handled": 0}
    assert (
        await db.scalars(select(DeployEvent).where(DeployEvent.system_id == project.id))
    ).all() == []
    assert captured["qa"] == []


async def test_backfill_multi_system_waits_for_all_deploys(client, db, seeded, captured):
    project = seeded["project"]
    project.auto_deploy = False
    svc = System(
        group_id=seeded["group"].id,
        gitlab_project_id=880002,
        path="team/auto-deploy-svc",
        name="ad-svc",
        code_prefix="ADSVC",
        default_branch="master",
        auto_deploy=False,
    )
    db.add(svc)
    await db.commit()
    await db.refresh(svc)

    now = utcnow()
    req, _t1 = await _seed_req(
        db, project, seeded["person"], task_status="done", merged_at=now - timedelta(minutes=5)
    )
    t2 = DevTask(
        requirement_id=req.id,
        code=f"TASK-AD-{_uid()}",
        status="done",
        creator_id=seeded["person"].id,
        system_id=svc.id,
        merged_at=now - timedelta(minutes=2),
    )
    db.add(t2)
    db.add(RequirementSystem(requirement_id=req.id, system_id=svc.id, role="related"))
    await db.commit()

    res = await deploy.backfill_virtual_deploys(db, system_ids={project.id, svc.id})
    assert res == {"created": 2, "handled": 2}
    events = (
        await db.scalars(
            select(DeployEvent)
            .where(DeployEvent.system_id.in_([project.id, svc.id]))
            .order_by(DeployEvent.id)
        )
    ).all()
    assert len(events) == 2
    # 第一个仓的虚拟部署先到：另一仓还没部署，按多仓规则跳过
    assert events[0].result["skipped"].get("deploy_pending") == [req.code]
    # 第二个仓补齐后才触发一次 QA
    assert events[1].result["triggered"] == [req.code]
    assert captured["qa"] == [(req.id, "默认", events[1].id)]


async def test_backfill_uses_merge_sha_from_webhook_event(client, db, seeded, captured):
    project = seeded["project"]
    project.auto_deploy = False
    await db.commit()
    _, task = await _seed_req(
        db,
        project,
        seeded["person"],
        task_status="done",
        merged_at=utcnow() - timedelta(minutes=3),
        mr_iid=777,
    )
    ge = GitlabEvent(
        group_id=seeded["group"].id,
        event_type="Merge Request Hook",
        payload={
            "object_attributes": {"iid": 777, "merge_commit_sha": "9" * 40},
            "project": {"id": project.gitlab_project_id},
        },
    )
    db.add(ge)
    await db.commit()
    try:
        res = await deploy.backfill_virtual_deploys(db, system_ids={project.id})
        assert res["created"] == 1
        events = (
            await db.scalars(select(DeployEvent).where(DeployEvent.system_id == project.id))
        ).all()
        assert len(events) == 1 and events[0].sha == "9" * 40
    finally:
        await db.delete(ge)
        await db.commit()


async def test_put_auto_deploy_false_backfills_history_and_workbench(
    client, admin_client, db, seeded, captured
):
    project = seeded["project"]
    assert project.auto_deploy is True
    merged_at = utcnow() - timedelta(minutes=3)
    req, task = await _seed_req(
        db, project, seeded["person"], task_status="done", merged_at=merged_at
    )
    db.add(
        RequirementDoc(
            requirement_id=req.id,
            filename="需求.md",
            version=1,
            is_final=True,
            content=b"x",
        )
    )
    await db.commit()

    r = await admin_client.put(f"/api/systems/{project.id}", json={"auto_deploy": False})
    assert r.status_code == 200, r.text
    events = (
        await db.scalars(select(DeployEvent).where(DeployEvent.system_id == project.id))
    ).all()
    assert len(events) == 1
    ev = events[0]
    assert ev.is_virtual is True and ev.sha == f"virtual-{task.id}"
    assert ev.handled_at is not None
    assert captured["qa"] == [(req.id, "默认", ev.id)]

    gate = await requirement_gate(db, req)
    assert not any(x.startswith("deploy") for x in gate.reasons), gate.reasons

    token, _ = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    rows = {
        row["id"]: row
        for row in (await client.get("/api/workbench", params={"system_id": project.id})).json()[
            "requirements"
        ]
    }
    row = rows[req.id]
    assert row["deploy_on"] is True
    assert row["deploy"]["virtual"] is True and row["deploy"]["mapped"] is True
    assert row["deploy"]["status"] == "success"
    assert row["systems"][0]["deploy"]["virtual"] is True


async def test_deploy_poll_runs_backfill_each_round(client, db, seeded, captured):
    project = seeded["project"]
    project.auto_deploy = False
    await db.commit()
    req, _task = await _seed_req(
        db,
        project,
        seeded["person"],
        task_status="done",
        merged_at=utcnow() - timedelta(minutes=2),
    )
    res = await deploy_poll(db)
    assert res["backfilled"] == 1
    events = (
        await db.scalars(select(DeployEvent).where(DeployEvent.system_id == project.id))
    ).all()
    assert len(events) == 1 and events[0].handled_at is not None
    assert captured["qa"] == [(req.id, "默认", events[0].id)]
