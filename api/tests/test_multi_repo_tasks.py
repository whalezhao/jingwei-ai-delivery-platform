"""多仓任务归属：第二仓任务的 autoflow / backfill / MR 建单 / 评审通知按 DevTask.system_id 定位。"""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from conftest import login_as
from sqlalchemy import or_, select

from vega.autoflow import try_autoflow
from vega.gitlab import GitlabClient
from vega.jobs import mr_review_backfill, notify_review_mismatch
from vega.models import (
    DevGroup,
    DevTask,
    MrReview,
    NotifyLog,
    Person,
    Requirement,
    RequirementDoc,
    RequirementSystem,
    RunnerTask,
    System,
    SystemOwner,
    utcnow,
)
from vega.routers.runner_api import _finish_dev_task, _notify_review_result
from vega.schemas import TaskResultIn

SHA = "d" * 40


async def _add_system(db, group: DevGroup, *, prefix: str = "MRT") -> System:
    s = System(
        group_id=group.id,
        gitlab_project_id=uuid.uuid4().int % 100000,
        path=f"team/mrt-{uuid.uuid4().hex[:8]}",
        name="mrt-svc",
        code_prefix=prefix,
        default_branch="main",
        mr_target_branch="main",
    )
    db.add(s)
    await db.flush()
    return s


async def _add_person(db, *, name: str, uid: str) -> Person:
    suffix = uuid.uuid4().hex[:6]
    p = Person(
        name=name,
        username=f"mrt-{suffix}",
        gitlab_username=f"mrt-{suffix}",
        octo_uid=f"{uid}-{suffix}",
    )
    db.add(p)
    await db.flush()
    return p


def _code(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


@pytest.fixture(autouse=True)
async def _cleanup(db):
    yield
    req_ids = list(
        (await db.scalars(select(Requirement.id).where(Requirement.code.like("REQ-MRT-%")))).all()
    )
    task_ids = list(
        (await db.scalars(select(DevTask.id).where(DevTask.code.like("TASK-MRT-%")))).all()
    )
    if req_ids or task_ids:
        for rt in (
            await db.scalars(
                select(RunnerTask).where(
                    or_(
                        RunnerTask.requirement_id.in_(req_ids or [-1]),
                        RunnerTask.dev_task_id.in_(task_ids or [-1]),
                    )
                )
            )
        ).all():
            await db.delete(rt)
    for m in (await db.scalars(select(MrReview).where(MrReview.title.like("mrt-%")))).all():
        await db.delete(m)
    for t in (await db.scalars(select(DevTask).where(DevTask.code.like("TASK-MRT-%")))).all():
        await db.delete(t)
    for rs in (
        await db.scalars(
            select(RequirementSystem).where(RequirementSystem.requirement_id.in_(req_ids or [-1]))
        )
    ).all():
        await db.delete(rs)
    for r in (await db.scalars(select(Requirement).where(Requirement.code.like("REQ-MRT-%")))).all():
        await db.delete(r)
    svc_ids = list(
        (await db.scalars(select(System.id).where(System.path.like("team/mrt-%")))).all()
    )
    for so in (
        await db.scalars(select(SystemOwner).where(SystemOwner.system_id.in_(svc_ids or [-1])))
    ).all():
        await db.delete(so)
    for s in (await db.scalars(select(System).where(System.path.like("team/mrt-%")))).all():
        await db.delete(s)
    for p in (await db.scalars(select(Person).where(Person.username.like("mrt-%")))).all():
        await db.delete(p)
    for n in (
        await db.scalars(
            select(NotifyLog).where(
                or_(NotifyLog.content.like("%TASK-MRT-%"), NotifyLog.content.like("%REQ-MRT-%"))
            )
        )
    ).all():
        await db.delete(n)
    await db.commit()


class _FakeGL:
    def __init__(self, *, target: str = "main"):
        self.target = target
        self.calls: list[tuple] = []

    async def mr_detail(self, client, project_id, mr_iid):
        self.calls.append(("detail", project_id, mr_iid))
        return {
            "iid": mr_iid,
            "state": "opened",
            "sha": SHA,
            "target_branch": self.target,
            "draft": False,
            "merge_status": "can_be_merged",
            "author": {},
        }

    async def mr_pipelines(self, client, project_id, mr_iid):
        return []

    async def approve_mr(self, client, project_id, mr_iid):
        self.calls.append(("approve", project_id, mr_iid))
        return True

    async def merge_mr(self, client, project_id, mr_iid, sha):
        self.calls.append(("merge", project_id, mr_iid, sha))
        return {"state": "merged"}

    async def add_mr_note(self, client, project_id, mr_iid, body):
        self.calls.append(("note", project_id, mr_iid))
        return {}


async def _seed_two_repo_tasks(db, seeded, *, svc: System, iid: int):
    req = Requirement(
        system_id=seeded["project"].id,
        code=_code("REQ-MRT"),
        title="多仓任务",
        status="confirmed",
        claimant_id=seeded["person"].id,
    )
    db.add(req)
    await db.flush()
    db.add_all(
        [
            RequirementSystem(requirement_id=req.id, system_id=seeded["project"].id, role="primary"),
            RequirementSystem(requirement_id=req.id, system_id=svc.id, role="related"),
        ]
    )
    primary = DevTask(
        requirement_id=req.id,
        system_id=seeded["project"].id,
        code=_code("TASK-MRT-PRI"),
        status="mr_created",
        creator_id=seeded["person"].id,
        mr_iid=iid,
    )
    related = DevTask(
        requirement_id=req.id,
        system_id=svc.id,
        code=_code("TASK-MRT-REL"),
        status="mr_created",
        creator_id=seeded["person"].id,
        mr_iid=iid,
    )
    db.add_all([primary, related])
    await db.flush()
    return req, primary, related


async def test_autoflow_merge_finishes_related_repo_task(client, db, seeded):
    svc = await _add_system(db, seeded["group"])
    svc.auto_approve_prefixes = ["api/"]
    req, primary, related = await _seed_two_repo_tasks(db, seeded, svc=svc, iid=8101)
    review = MrReview(
        system_id=svc.id,
        group_id=seeded["group"].id,
        mr_iid=8101,
        head_sha=SHA,
        title="mrt-autoflow",
        changed_files=["api/vega/x.py"],
        verdict="approve",
        commented=True,
    )
    db.add(review)
    await db.commit()

    gl = _FakeGL()
    await try_autoflow(db, seeded["group"], svc, review, gl, None)
    await db.commit()
    await db.refresh(primary)
    await db.refresh(related)
    await db.refresh(req)
    assert review.flow_state == "merged" and ("merge", svc.gitlab_project_id, 8101, SHA) in gl.calls
    assert related.status == "done" and related.merged_at is not None
    assert primary.status == "mr_created"  # 主仓同名 MR 不受影响
    assert req.status != "online"
    logs = (
        await db.scalars(select(NotifyLog).where(NotifyLog.reason == "mr_merged"))
    ).all()
    mine = [l for l in logs if related.code in l.content]
    assert len(mine) == 1 and primary.code not in mine[0].content


async def test_mr_review_backfill_uses_task_repo(db, seeded, monkeypatch):
    svc = await _add_system(db, seeded["group"])
    svc.audit_prefixes = ["api/"]
    seeded["project"].audit_prefixes = ["api/"]
    req = Requirement(
        system_id=seeded["project"].id,
        code=_code("REQ-MRT"),
        title="补评审",
        status="confirmed",
    )
    db.add(req)
    await db.flush()
    task = DevTask(
        requirement_id=req.id,
        system_id=svc.id,
        code=_code("TASK-MRT-BACKFILL"),
        status="mr_created",
        creator_id=seeded["person"].id,
        mr_iid=8102,
        updated_at=utcnow() - timedelta(minutes=20),
    )
    db.add(task)
    await db.commit()

    calls: list[tuple] = []

    async def fake_enqueue(group_id, gitlab_project_id, payload):
        calls.append(
            (group_id, gitlab_project_id, (payload.get("object_attributes") or {}).get("iid"))
        )

    monkeypatch.setattr("vega.routers.webhooks._enqueue_mr_review_if_needed", fake_enqueue)
    result = await mr_review_backfill(db)
    assert (seeded["group"].id, svc.gitlab_project_id, 8102) in calls
    assert (seeded["group"].id, seeded["project"].gitlab_project_id, 8102) not in calls
    assert result["backfilled"] >= 1


async def test_finish_dev_task_creates_mr_in_task_project(db, seeded, monkeypatch):
    svc = await _add_system(db, seeded["group"])
    req = Requirement(
        system_id=seeded["project"].id,
        code=_code("REQ-MRT"),
        title="第二仓建 MR",
        status="confirmed",
    )
    db.add(req)
    await db.flush()
    dev = DevTask(
        requirement_id=req.id,
        system_id=svc.id,
        code=_code("TASK-MRT-FINISH"),
        status="running",
        creator_id=seeded["person"].id,
        branch="feature/mrt/t1",
    )
    db.add(dev)
    await db.flush()
    rt = RunnerTask(
        type="dev_task",
        payload={},
        requirement_id=req.id,
        dev_task_id=dev.id,
        status="claimed",
    )
    db.add(rt)
    await db.commit()

    captured: list[dict] = []

    async def fake_create_mr(
        self, client, system_id, *, source, target, title, description, assignee_usernames, labels="ai-gen"
    ):
        captured.append(
            {"project_id": system_id, "source": source, "target": target, "title": title}
        )
        return {"iid": 8103, "web_url": "http://gitlab.test/mr/8103"}

    monkeypatch.setattr(GitlabClient, "create_mr", fake_create_mr)
    await _finish_dev_task(db, rt, TaskResultIn(status="done", data={"status": "pushed"}))
    await db.commit()
    await db.refresh(dev)
    assert len(captured) == 1
    assert captured[0]["project_id"] == svc.gitlab_project_id
    assert captured[0]["target"] == "main"
    assert captured[0]["source"] == "feature/mrt/t1"
    assert dev.status == "mr_created" and dev.mr_iid == 8103


async def test_notify_review_result_finds_related_task(db, seeded):
    svc = await _add_system(db, seeded["group"])
    pri_creator = await _add_person(db, name="主仓创建人", uid="uid-mrt-pri")
    rel_creator = await _add_person(db, name="关联仓创建人", uid="uid-mrt-rel")
    req = Requirement(
        system_id=seeded["project"].id,
        code=_code("REQ-MRT"),
        title="评审通知",
        status="confirmed",
    )
    db.add(req)
    await db.flush()
    primary = DevTask(
        requirement_id=req.id,
        system_id=seeded["project"].id,
        code=_code("TASK-MRT-PRI"),
        status="mr_created",
        creator_id=pri_creator.id,
        mr_iid=8104,
        mr_url="http://gitlab.test/pri/8104",
    )
    related = DevTask(
        requirement_id=req.id,
        system_id=svc.id,
        code=_code("TASK-MRT-REL"),
        status="mr_created",
        creator_id=rel_creator.id,
        mr_iid=8104,
        mr_url="http://gitlab.test/rel/8104",
    )
    review = MrReview(
        system_id=svc.id,
        group_id=seeded["group"].id,
        mr_iid=8104,
        head_sha=SHA,
        title="mrt-notify",
        verdict="modify",
        summary="需要修改",
    )
    db.add_all([primary, related, review])
    await db.commit()

    await _notify_review_result(db, seeded["group"], svc, review)
    await db.commit()
    logs = (
        await db.scalars(select(NotifyLog).where(NotifyLog.reason == "mr_reviewed"))
    ).all()
    mine = [l for l in logs if related.code in l.content]
    assert len(mine) == 1
    assert primary.code not in mine[0].content
    assert rel_creator.octo_uid in mine[0].mentioned_uids
    assert pri_creator.octo_uid not in mine[0].mentioned_uids


async def test_notify_review_mismatch_mentions_task_repo_owner(db, seeded):
    svc = await _add_system(db, seeded["group"])
    owner_p = await _add_person(db, name="关联仓负责人", uid="uid-mrt-owner")
    db.add(SystemOwner(system_id=svc.id, person_id=owner_p.id))
    req = Requirement(
        system_id=seeded["project"].id,
        code=_code("REQ-MRT"),
        title="提交不一致",
        status="confirmed",
    )
    db.add(req)
    await db.flush()
    task = DevTask(
        requirement_id=req.id,
        system_id=svc.id,
        code=_code("TASK-MRT-MISMATCH"),
        status="mr_created",
        creator_id=seeded["person"].id,
        mr_iid=8105,
    )
    db.add(task)
    await db.commit()

    await notify_review_mismatch(db, seeded["group"], req, task, "a" * 40, "b" * 40)
    await db.commit()
    logs = (
        await db.scalars(select(NotifyLog).where(NotifyLog.reason == "review_sha_mismatch"))
    ).all()
    mine = [l for l in logs if task.code in l.content]
    assert len(mine) == 1 and owner_p.octo_uid in mine[0].mentioned_uids


async def test_workbench_matches_mr_of_related_repo_task(client, db, seeded):
    token, _ = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    svc = await _add_system(db, seeded["group"])
    req, primary, related = await _seed_two_repo_tasks(db, seeded, svc=svc, iid=8106)
    primary.mr_iid = None  # 只有关联仓任务建了 MR
    db.add(RequirementDoc(requirement_id=req.id, filename="需求.md", version=1, is_final=True, content=b"x"))
    db.add(
        MrReview(
            system_id=svc.id,
            group_id=seeded["group"].id,
            mr_iid=8106,
            head_sha=SHA,
            title="mrt-wb",
            verdict="approve",
            gate="",
        )
    )
    await db.commit()

    # 关联仓视角：能看到主仓需求，且任务按 (关联仓, iid) 对上评审
    row = next(
        r
        for r in (await client.get("/api/workbench", params={"system_id": svc.id})).json()[
            "requirements"
        ]
        if r["id"] == req.id
    )
    item = next(t for t in row["tasks"] if t["id"] == related.id)
    assert item["mr"] is not None and item["mr"]["verdict"] == "approve"
    assert item["mr"]["target_branch"] == "main"

    # 主仓视角：关联仓任务的 MR 同样能对上
    row = next(
        r
        for r in (
            await client.get("/api/workbench", params={"system_id": seeded["project"].id})
        ).json()["requirements"]
        if r["id"] == req.id
    )
    item = next(t for t in row["tasks"] if t["id"] == related.id)
    assert item["mr"] is not None and item["mr"]["verdict"] == "approve"
