"""Bug 反馈与修复流程：迭代分支快照、子需求链路、分支覆盖与工作台父子关系。"""

from __future__ import annotations

import uuid

import pytest_asyncio
from conftest import login_as, seed_passed_review
from sqlalchemy import delete, select

from vega.autoflow import try_autoflow
from vega.bug_feedback import deploy_allowed_refs
from vega.gitlab import GitlabClient
from vega.models import (
    DeployEvent,
    DevTask,
    DevTaskEvent,
    MrReview,
    PlanAttachment,
    PlanEvent,
    PlanMessage,
    PlanReview,
    PlanVersion,
    Requirement,
    RequirementDoc,
    RequirementSystem,
    RunnerTask,
    utcnow,
)
from vega.routers.runner_api import _finish_dev_task
from vega.routers.webhooks import _store_deploy_event
from vega.schemas import TaskResultIn

SHA = "c" * 40


@pytest_asyncio.fixture
async def fb_cleanup(db):
    req_ids: list[int] = []
    yield req_ids
    if not req_ids:
        return
    task_ids = (
        await db.scalars(select(DevTask.id).where(DevTask.requirement_id.in_(req_ids)))
    ).all()
    if task_ids:
        await db.execute(delete(DevTaskEvent).where(DevTaskEvent.dev_task_id.in_(task_ids)))
    for model in (
        DevTask,
        PlanAttachment,
        PlanEvent,
        PlanReview,
        PlanMessage,
        PlanVersion,
        RunnerTask,
        RequirementDoc,
        RequirementSystem,
    ):
        await db.execute(delete(model).where(model.requirement_id.in_(req_ids)))
    await db.execute(delete(Requirement).where(Requirement.id.in_(req_ids)))
    await db.commit()


async def _person_client(client, db, seeded):
    token, person = await login_as(client, db, seeded["person"].gitlab_username)
    client.headers["Authorization"] = f"Bearer {token}"
    return person


async def _mk_parent(client, seeded, *, title="已上线需求") -> int:
    r = await client.post(
        "/api/requirements", json={"system_id": seeded["project"].id, "title": title}
    )
    assert r.status_code == 200, r.text
    req_id = r.json()["id"]
    r = await client.post(f"/api/requirements/{req_id}/claim")
    assert r.status_code == 200, r.text
    return req_id


async def _add_done_task(db, req_id: int, *, branch: str, system_id: int, creator_id: int) -> None:
    db.add(
        DevTask(
            requirement_id=req_id,
            system_id=system_id,
            code=f"TASK-FB-{uuid.uuid4().hex[:8]}",
            status="done",
            creator_id=creator_id,
            branch=branch,
            merged_at=utcnow(),
        )
    )
    await db.commit()


def test_task_base_branch_priority():
    """开发基准分支优先级：迭代快照 > 系统 AI 基准分支 > MR 目标分支 > 默认分支。"""
    from vega.bug_feedback import mr_target_branch, task_base_branch
    from vega.models import Requirement, System

    project = System(
        id=701,
        default_branch="master",
        dev_base_branch="develop",
        mr_target_branch="nightly",
    )
    plain = Requirement(title="普通需求")
    assert task_base_branch(plain, project) == "develop"
    assert mr_target_branch(plain, project) == "nightly"
    assert mr_target_branch(None, project) == "nightly"

    project.dev_base_branch = None
    assert task_base_branch(plain, project) == "nightly"
    project.dev_base_branch = ""
    assert task_base_branch(plain, project) == "nightly"
    project.mr_target_branch = ""
    assert task_base_branch(plain, project) == "master"

    project.dev_base_branch = "develop"
    project.mr_target_branch = "nightly"
    snap = Requirement(title="Bug 修复", iteration_branches={"701": "release/iter"})
    assert task_base_branch(snap, project) == "release/iter"


async def test_dev_task_base_branch_uses_system_config(client, db, seeded, fb_cleanup):
    """系统配置了 AI 开发基准分支：定稿方案入队的 dev_task payload 用它作 base_branch。"""
    await _person_client(client, db, seeded)
    req_id = await _mk_parent(client, seeded, title="系统基准分支需求")
    fb_cleanup.append(req_id)
    project = seeded["project"]
    project.dev_base_branch = "develop/base"
    project.mr_target_branch = "develop/base"
    await db.commit()

    v = await client.post(
        f"/api/requirements/{req_id}/plan-versions", json={"content": "# 基准分支方案\n正文"}
    )
    assert v.status_code == 200, v.text
    await seed_passed_review(db, v.json()["id"])
    r = await client.post(f"/api/requirements/{req_id}/plan-versions/{v.json()['id']}/finalize")
    assert r.status_code == 200, r.text
    dev = await db.scalar(
        select(DevTask).where(DevTask.requirement_id == req_id).order_by(DevTask.id)
    )
    assert dev
    payload = (
        await db.scalar(
            select(RunnerTask)
            .where(RunnerTask.dev_task_id == dev.id, RunnerTask.type == "dev_task")
            .order_by(RunnerTask.id.desc())
        )
    ).payload
    assert payload["base_branch"] == "develop/base"
    assert payload["default_branch"] == project.default_branch


async def test_bug_feedback_snapshots_branch_and_overrides_task_base(
    client, admin_client, db, seeded, fb_cleanup, monkeypatch
):
    person = await _person_client(client, db, seeded)
    parent_id = await _mk_parent(client, seeded, title="已上线父需求")
    fb_cleanup.append(parent_id)
    parent = await db.get(Requirement, parent_id)
    parent.status = "online"
    await db.commit()
    await _add_done_task(
        db,
        parent_id,
        branch="release/2026-12-iter",
        system_id=seeded["project"].id,
        creator_id=person.id,
    )

    r = await client.post(
        f"/api/requirements/{parent_id}/bug-feedback",
        json={"content": "线上登录偶发 500\n复现步骤：点击登录"},
    )
    assert r.status_code == 200, r.text
    child = r.json()["requirement"]
    child_id = child["id"]
    fb_cleanup.append(child_id)
    assert child["req_type"] == "bug"
    assert child["parent_requirement_id"] == parent_id
    assert child["bug_round"] == 1
    assert child["status"] == "claimed"
    assert child["iteration_branches"] == {str(seeded["project"].id): "release/2026-12-iter"}
    assert child["description"] == "线上登录偶发 500\n复现步骤：点击登录"
    assert r.json()["message_error"] is None

    # 反馈内容作为首条方案消息入队
    rt = await db.scalar(
        select(RunnerTask)
        .where(RunnerTask.requirement_id == child_id, RunnerTask.type == "plan_turn")
        .order_by(RunnerTask.id.desc())
    )
    assert rt and "线上登录偶发 500" in str(rt.payload)

    # 轮次列表：父/子互相可见，包含子需求这一轮
    for qid in (parent_id, child_id):
        r = await client.get(f"/api/requirements/{qid}/bug-rounds")
        assert r.status_code == 200, r.text
        rounds = r.json()
        assert [x["id"] for x in rounds] == [child_id]
        assert rounds[0]["bug_round"] == 1
        assert rounds[0]["task_id"] is None

    # 定稿 Bug 方案 → 开发任务基准分支用迭代分支，默认分支不改
    v = await client.post(
        f"/api/requirements/{child_id}/plan-versions", json={"content": "# 登录 500 修复方案\n正文"}
    )
    assert v.status_code == 200, v.text
    await seed_passed_review(db, v.json()["id"])
    r = await client.post(f"/api/requirements/{child_id}/plan-versions/{v.json()['id']}/finalize")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "confirmed"
    dev = await db.scalar(
        select(DevTask).where(DevTask.requirement_id == child_id).order_by(DevTask.id)
    )
    assert dev
    payload = (
        await db.scalar(
            select(RunnerTask)
            .where(RunnerTask.dev_task_id == dev.id, RunnerTask.type == "dev_task")
            .order_by(RunnerTask.id.desc())
        )
    ).payload
    assert payload["base_branch"] == "release/2026-12-iter"
    assert payload["default_branch"] == seeded["project"].default_branch

    # 建 MR 的目标分支同样覆盖为迭代分支
    captured: list[dict] = []

    async def fake_create_mr(
        self, client, system_id, *, source, target, title, description, assignee_usernames, labels="ai-gen"
    ):
        captured.append({"target": target, "source": source})
        return {"iid": 9101, "web_url": "http://gitlab.test/mr/9101"}

    monkeypatch.setattr(GitlabClient, "create_mr", fake_create_mr)

    async def fake_branch_exists(self, client, system_id, branch):
        return True

    async def fake_compare_refs(self, client, system_id, from_ref, to_ref):
        return {"commits": [{"id": SHA}], "diffs": [{"new_path": "api/vega/x.py"}]}

    monkeypatch.setattr(GitlabClient, "branch_exists", fake_branch_exists)
    monkeypatch.setattr(GitlabClient, "compare_refs", fake_compare_refs)
    rt_dev = await db.scalar(
        select(RunnerTask).where(RunnerTask.dev_task_id == dev.id, RunnerTask.type == "dev_task")
    )
    await _finish_dev_task(db, rt_dev, TaskResultIn(status="done", data={"status": "pushed"}))
    await db.commit()
    await db.refresh(dev)
    assert captured and captured[0]["target"] == "release/2026-12-iter"
    assert dev.status == "mr_created" and dev.mr_iid == 9101

    # 任务建好后轮次列表可跳到开发任务详情
    r = await client.get(f"/api/requirements/{parent_id}/bug-rounds")
    assert r.status_code == 200, r.text
    assert r.json()[0]["task_id"] == dev.id


async def test_bug_feedback_fallback_and_round2_inherits_root_snapshot(
    client, db, seeded, fb_cleanup
):
    person = await _person_client(client, db, seeded)
    root_id = await _mk_parent(client, seeded, title="无任务父需求")
    fb_cleanup.append(root_id)
    root = await db.get(Requirement, root_id)
    root.status = "online"
    await db.commit()

    # 父需求没有已完成的开发任务：回退到系统 mr_target_branch
    r = await client.post(
        f"/api/requirements/{root_id}/bug-feedback", json={"content": "第一轮反馈"}
    )
    assert r.status_code == 200, r.text
    round1_id = r.json()["requirement"]["id"]
    fb_cleanup.append(round1_id)
    assert r.json()["requirement"]["iteration_branches"] == {
        str(seeded["project"].id): seeded["project"].mr_target_branch
    }

    # 第一轮未上线时仍从根需求页反馈：不能生成平级第 1 轮
    r = await client.post(
        f"/api/requirements/{root_id}/bug-feedback", json={"content": "抢跑反馈"}
    )
    assert r.status_code == 400, r.text

    # 第一轮上线且它的修复任务分支与根快照不同：从原需求页再反馈仍接成第二轮并继承根快照
    round1 = await db.get(Requirement, round1_id)
    round1.status = "online"
    await db.commit()
    await _add_done_task(
        db,
        round1_id,
        branch="fix/round1-other",
        system_id=seeded["project"].id,
        creator_id=person.id,
    )
    r = await client.post(
        f"/api/requirements/{root_id}/bug-feedback", json={"content": "第二轮反馈"}
    )
    assert r.status_code == 200, r.text
    round2 = r.json()["requirement"]
    fb_cleanup.append(round2["id"])
    assert round2["bug_round"] == 2
    assert round2["parent_requirement_id"] == round1_id
    assert round2["iteration_branches"] == {
        str(seeded["project"].id): seeded["project"].mr_target_branch
    }

    rounds = (await client.get(f"/api/requirements/{root_id}/bug-rounds")).json()
    assert [x["id"] for x in rounds] == [round1_id, round2["id"]]
    assert [x["bug_round"] for x in rounds] == [1, 2]


async def test_bug_feedback_requires_online_parent(client, db, seeded, fb_cleanup):
    await _person_client(client, db, seeded)
    pool_id = await _mk_parent(client, seeded)
    fb_cleanup.append(pool_id)
    # _mk_parent 后 status=claimed，未上线
    r = await client.post(f"/api/requirements/{pool_id}/bug-feedback", json={"content": "x"})
    assert r.status_code == 400, r.text


async def test_workbench_keeps_online_parent_for_bug_round(client, admin_client, db, seeded, fb_cleanup):
    person = await _person_client(client, db, seeded)
    parent_id = await _mk_parent(client, seeded, title="反馈父需求")
    fb_cleanup.append(parent_id)
    parent = await db.get(Requirement, parent_id)
    parent.status = "online"
    await db.commit()
    await _add_done_task(
        db,
        parent_id,
        branch="release/wb",
        system_id=seeded["project"].id,
        creator_id=person.id,
    )

    r = await client.post(
        f"/api/requirements/{parent_id}/bug-feedback", json={"content": "工作台反馈"}
    )
    assert r.status_code == 200, r.text
    child_id = r.json()["requirement"]["id"]
    fb_cleanup.append(child_id)

    r = await admin_client.get("/api/workbench", params={"system_id": seeded["project"].id})
    assert r.status_code == 200, r.text
    by_id = {x["id"]: x for x in r.json()["requirements"]}
    assert parent_id in by_id and child_id in by_id
    assert by_id[child_id]["parent_requirement_id"] == parent_id
    assert by_id[child_id]["bug_round"] == 1
    assert by_id[child_id]["iteration_branches"] == {str(seeded["project"].id): "release/wb"}
    assert by_id[parent_id]["req_type"] == "requirement"


class _FakeGL:
    def __init__(self, target: str):
        self.target = target
        self.calls: list[str] = []

    async def mr_detail(self, client, system_id, mr_iid):
        self.calls.append("detail")
        return {
            "iid": mr_iid,
            "state": "opened",
            "sha": SHA,
            "target_branch": self.target,
            "draft": False,
            "merge_status": "can_be_merged",
            "author": {"username": "zhang", "email": "z@t.cn"},
        }

    async def mr_pipelines(self, client, system_id, mr_iid):
        return [{"id": 1, "sha": SHA, "status": "success"}]

    async def branch_exists(self, client, system_id, branch):
        return True

    async def compare_refs(self, client, system_id, from_ref, to_ref):
        return {"commits": [{"id": SHA}], "diffs": [{"new_path": "api/x.py"}]}

    async def approve_mr(self, client, system_id, mr_iid):
        self.calls.append("approve")
        return True

    async def merge_mr(self, client, system_id, mr_iid, sha):
        self.calls.append("merge")
        return {"state": "merged"}

    async def add_mr_note(self, client, system_id, mr_iid, body):
        self.calls.append("note")
        return {}


async def test_autoflow_merges_any_target_branch_including_iteration(db, seeded, fb_cleanup):
    """自动放行不绑定目标分支：迭代分支与系统配置不符的目标分支按同一套硬门禁放行。"""
    project = seeded["project"]
    project.auto_approve_prefixes = ["api/"]
    req = Requirement(
        system_id=project.id,
        code=f"REQ-FB-{uuid.uuid4().hex[:8]}",
        title="Bug 自动合并",
        status="confirmed",
        req_type="bug",
        iteration_branches={str(project.id): "release/iter"},
    )
    db.add(req)
    await db.flush()
    fb_cleanup.append(req.id)
    iids: list[int] = []
    try:
        for target, iid in (("release/iter", 9201), ("nightly", 9202)):
            dev = DevTask(
                requirement_id=req.id,
                system_id=project.id,
                code=f"TASK-FB-{uuid.uuid4().hex[:8]}",
                status="mr_created",
                creator_id=seeded["person"].id,
                mr_iid=iid,
            )
            db.add(dev)
            review = MrReview(
                system_id=project.id,
                group_id=seeded["group"].id,
                mr_iid=iid,
                head_sha=SHA,
                title="fix: bug",
                changed_files=["api/vega/x.py"],
                verdict="approve",
                gate="",
                commented=True,
                flow_state="",
            )
            db.add(review)
            iids.append(iid)
            await db.commit()
            gl = _FakeGL(target)
            await try_autoflow(db, seeded["group"], project, review, gl, None)
            await db.commit()
            await db.refresh(dev)
            assert "merge" in gl.calls and review.flow_state == "merged"
            assert dev.status == "done"
    finally:
        await db.execute(delete(MrReview).where(MrReview.mr_iid.in_(iids)))
        await db.commit()


async def test_deploy_allowed_refs_include_iteration_branch(db, seeded, fb_cleanup):
    project = seeded["project"]
    req = Requirement(
        system_id=project.id,
        code=f"REQ-FB-{uuid.uuid4().hex[:8]}",
        title="部署分支",
        status="confirmed",
        req_type="bug",
        iteration_branches={str(project.id): "release/deploy"},
    )
    db.add(req)
    await db.flush()
    fb_cleanup.append(req.id)
    await db.commit()
    allowed = await deploy_allowed_refs(db, project)
    assert "release/deploy" in allowed and project.mr_target_branch in allowed
    sha = uuid.uuid4().hex * 2
    event_id = await _store_deploy_event(db, project, "test", "release/deploy", sha, {})
    assert event_id is not None
    await db.execute(delete(DeployEvent).where(DeployEvent.sha == sha))
    await db.commit()
