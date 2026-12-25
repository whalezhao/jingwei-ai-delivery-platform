"""pending 开发任务自动补派：缺凭证保持 pending，补齐后入队，回池/归档跳过，重复扫描幂等。"""
from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select

from vega.config import get_settings
from vega.crypto import encrypt
from vega.jobs import dispatch_pending_tasks
from vega.models import (
    DevGroup,
    DevTask,
    GroupMember,
    Person,
    PersonGitlabAccount,
    Requirement,
    RunnerTask,
    System,
    utcnow,
)

NO_ACCOUNT_ERR = "该成员未绑定本研发组的 GitLab 账号"


async def _seed_pending(
    db,
    *,
    req_status: str = "confirmed",
    bind_account: bool = True,
) -> dict:
    suffix = uuid.uuid4().hex[:8]
    person = Person(
        name=f"scan-{suffix}", username=f"scan-{suffix}", gitlab_username=f"scan-{suffix}"
    )
    db.add(person)
    await db.flush()
    group = DevGroup(name=f"scan-g-{suffix}", gitlab_base_url="http://gitlab.scan.test")
    db.add(group)
    await db.flush()
    gm = GroupMember(group_id=group.id, person_id=person.id)
    if bind_account:
        acc = PersonGitlabAccount(
            person_id=person.id,
            base_url="http://gitlab.scan.test",
            username=f"scan-{suffix}",
            token_enc=encrypt(get_settings().secret_key, "gl-token"),
        )
        db.add(acc)
        await db.flush()
        gm.gitlab_account_id = acc.id
    db.add(gm)
    project = System(
        group_id=group.id,
        gitlab_project_id=uuid.uuid4().int % 10_000_000,
        path=f"team/scan-{suffix}",
        name=f"scan-{suffix}",
        code_prefix="SCN",
        default_branch="main",
    )
    db.add(project)
    await db.flush()
    req = Requirement(
        system_id=project.id,
        code=f"REQ-SCN-{suffix}",
        title="扫描补派测试",
        status=req_status,
    )
    db.add(req)
    await db.flush()
    task = DevTask(
        requirement_id=req.id,
        system_id=project.id,
        code=f"TASK-REQ-SCN-{suffix}",
        title="扫描补派测试",
        status="pending",
        creator_id=person.id,
    )
    db.add(task)
    await db.commit()
    return {
        "person": person,
        "group": group,
        "gm": gm,
        "project": project,
        "req": req,
        "task": task,
    }


async def _runner_tasks(db, task_id: int) -> list[RunnerTask]:
    return list(
        (await db.scalars(select(RunnerTask).where(RunnerTask.dev_task_id == task_id))).all()
    )


async def test_missing_token_stays_pending(db):
    data = await _seed_pending(db, bind_account=False)
    task = data["task"]

    await dispatch_pending_tasks(db)

    await db.refresh(task)
    assert task.status == "pending"
    assert task.dispatch_error == NO_ACCOUNT_ERR
    assert await _runner_tasks(db, task.id) == []


async def test_bind_token_then_scan_enqueues_once(db):
    data = await _seed_pending(db, bind_account=False)
    task = data["task"]

    await dispatch_pending_tasks(db)
    await db.refresh(task)
    assert task.status == "pending"
    assert task.dispatch_error == NO_ACCOUNT_ERR

    # 补录 token 并绑定到本组组员身份
    acc = PersonGitlabAccount(
        person_id=data["person"].id,
        base_url="http://gitlab.scan.test",
        username=f"scan-{uuid.uuid4().hex[:8]}",
        token_enc=encrypt(get_settings().secret_key, "gl-token"),
    )
    db.add(acc)
    await db.flush()
    gm = await db.get(GroupMember, data["gm"].id)
    gm.gitlab_account_id = acc.id
    await db.commit()

    await dispatch_pending_tasks(db)
    await db.refresh(task)
    assert task.status == "queued"
    assert task.dispatch_error is None
    assert task.branch
    rows = await _runner_tasks(db, task.id)
    assert len(rows) == 1
    assert rows[0].type == "dev_task"
    assert rows[0].payload["dev_task_id"] == task.id

    # 重复扫描：任务已是 queued，不再重复入队
    await dispatch_pending_tasks(db)
    assert len(await _runner_tasks(db, task.id)) == 1


@pytest.mark.parametrize("req_status", ["pool", "archived", "online"])
async def test_pool_and_archived_skipped(db, req_status):
    data = await _seed_pending(db, req_status=req_status, bind_account=True)
    task = data["task"]

    await dispatch_pending_tasks(db)

    await db.refresh(task)
    assert task.status == "pending"
    assert task.dispatch_error is None
    assert await _runner_tasks(db, task.id) == []


async def test_missing_requirement_skipped(db):
    data = await _seed_pending(db, bind_account=True)
    orphan = DevTask(
        requirement_id=999_999_999,
        code=f"TASK-REQ-ORPHAN-{uuid.uuid4().hex[:8]}",
        title="孤儿任务",
        status="pending",
        creator_id=data["person"].id,
    )
    db.add(orphan)
    await db.commit()

    await dispatch_pending_tasks(db)

    await db.refresh(orphan)
    assert orphan.status == "pending"
    assert await _runner_tasks(db, orphan.id) == []


async def test_batch_limit_does_not_starve_behind_archived(db):
    data = await _seed_pending(db, bind_account=True)
    for i in range(50):
        suffix = uuid.uuid4().hex[:8]
        req = Requirement(
            system_id=data["project"].id,
            code=f"REQ-SCN-ARCH-{suffix}",
            title=f"归档积压 {i}",
            status="archived",
        )
        db.add(req)
        await db.flush()
        db.add(
            DevTask(
                requirement_id=req.id,
                system_id=data["project"].id,
                code=f"TASK-REQ-SCN-ARCH-{suffix}",
                title=f"归档积压 {i}",
                status="pending",
                creator_id=data["person"].id,
            )
        )
    await db.commit()

    await dispatch_pending_tasks(db)

    await db.refresh(data["task"])
    assert data["task"].status == "queued"
    assert len(await _runner_tasks(db, data["task"].id)) == 1


async def test_single_task_exception_isolated(db, monkeypatch):
    bad = await _seed_pending(db, bind_account=True)
    good = await _seed_pending(db, bind_account=True)
    import vega.routers.tasks as tasks_mod

    orig = tasks_mod.enqueue_dev_task
    bad_id = bad["task"].id

    async def flaky(d, t, *args, **kwargs):
        if t.id == bad_id:
            raise RuntimeError("boom")
        return await orig(d, t, *args, **kwargs)

    monkeypatch.setattr(tasks_mod, "enqueue_dev_task", flaky)

    await dispatch_pending_tasks(db)

    await db.refresh(bad["task"])
    await db.refresh(good["task"])
    assert bad["task"].status == "pending"
    assert good["task"].status == "queued"
    assert len(await _runner_tasks(db, good["task"].id)) == 1


async def test_new_task_after_merged_sibling_still_dispatched(db):
    """online 需求追加的新任务（创建晚于旧任务合并）仍应补派。"""
    data = await _seed_pending(db, req_status="confirmed")
    task = data["task"]
    old = DevTask(
        requirement_id=data["req"].id,
        system_id=data["project"].id,
        code=f"TASK-REQ-SCN-OLD-{uuid.uuid4().hex[:8]}",
        title="旧已完成任务",
        status="done",
        creator_id=data["person"].id,
        merged_at=utcnow() - timedelta(days=1),
    )
    db.add(old)
    await db.flush()
    old.updated_at = old.merged_at
    await db.commit()

    await dispatch_pending_tasks(db)

    await db.refresh(task)
    assert task.status == "queued"
    assert len(await _runner_tasks(db, task.id)) == 1


async def test_old_pending_task_blocked_by_merged_sibling(db):
    data = await _seed_pending(db, req_status="confirmed")
    task = data["task"]
    task.created_at = utcnow() - timedelta(hours=1)
    await db.commit()
    sibling = DevTask(
        requirement_id=data["req"].id,
        system_id=data["project"].id,
        code=f"TASK-REQ-SCN-MRG-{uuid.uuid4().hex[:8]}",
        title="同仓已完成任务",
        status="done",
        creator_id=data["person"].id,
        merged_at=utcnow(),
    )
    db.add(sibling)
    await db.commit()

    await dispatch_pending_tasks(db)

    await db.refresh(task)
    assert task.status == "pending"
    assert await _runner_tasks(db, task.id) == []
