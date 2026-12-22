"""失败开发任务自动重试：可恢复失败按退避次数重派，确定性失败不重试，回池/归档/运行中跳过。"""

from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select

from vega.config import get_settings
from vega.crypto import encrypt
from vega.db import sessionmaker
from vega.jobs import dispatch_pending_tasks, is_retryable_dev_error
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
from vega.routers.runner_api import _finish_dev_task
from vega.schemas import TaskResultIn

GIT_FETCH_ERR = (
    "RuntimeError: git fetch --prune oauth2:***@gitlab.scan.test 失败: remote: "
    "The project you were looking for could not be found or you don't have permission to view it."
)


async def _seed_failed(
    db,
    *,
    error: str | None = GIT_FETCH_ERR,
    status: str = "failed",
    retry_count: int = 0,
    age_minutes: int = 15,
    req_status: str = "confirmed",
    bind_account: bool = True,
) -> dict:
    suffix = uuid.uuid4().hex[:8]
    person = Person(
        name=f"retry-{suffix}", username=f"retry-{suffix}", gitlab_username=f"retry-{suffix}"
    )
    db.add(person)
    await db.flush()
    group = DevGroup(name=f"retry-g-{suffix}", gitlab_base_url="http://gitlab.scan.test")
    db.add(group)
    await db.flush()
    gm = GroupMember(group_id=group.id, person_id=person.id)
    if bind_account:
        acc = PersonGitlabAccount(
            person_id=person.id,
            base_url="http://gitlab.scan.test",
            username=f"retry-{suffix}",
            token_enc=encrypt(get_settings().secret_key, "gl-token"),
        )
        db.add(acc)
        await db.flush()
        gm.gitlab_account_id = acc.id
    db.add(gm)
    project = System(
        group_id=group.id,
        gitlab_project_id=uuid.uuid4().int % 10_000_000,
        path=f"team/retry-{suffix}",
        name=f"retry-{suffix}",
        code_prefix="RTY",
        default_branch="main",
    )
    db.add(project)
    await db.flush()
    req = Requirement(
        system_id=project.id,
        code=f"REQ-RTY-{suffix}",
        title="失败重试测试",
        status=req_status,
    )
    db.add(req)
    await db.flush()
    task = DevTask(
        requirement_id=req.id,
        system_id=project.id,
        code=f"TASK-REQ-RTY-{suffix}",
        title="失败重试测试",
        status=status,
        creator_id=person.id,
        error=error,
        retry_count=retry_count,
        updated_at=utcnow() - timedelta(minutes=age_minutes),
    )
    db.add(task)
    await db.commit()
    return {
        "person": person,
        "group": group,
        "project": project,
        "req": req,
        "task": task,
    }


async def _runner_tasks(db, task_id: int) -> list[RunnerTask]:
    return list(
        (await db.scalars(select(RunnerTask).where(RunnerTask.dev_task_id == task_id))).all()
    )


def test_error_classification():
    assert is_retryable_dev_error(GIT_FETCH_ERR)
    assert is_retryable_dev_error("RuntimeError: git clone 失败: Could not resolve host: gitlab.test")
    assert is_retryable_dev_error("提交失败：403 Forbidden")
    assert is_retryable_dev_error("Operation timed out after 300s")
    assert not is_retryable_dev_error("claude -p 退出码 1: model timeout")
    assert not is_retryable_dev_error("claude 执行完但分支上没有新提交")
    assert not is_retryable_dev_error("基线 main 已前进，自动 rebase 出现冲突，本次改动未推送")
    assert not is_retryable_dev_error("MR 创建失败：403 Forbidden")
    assert not is_retryable_dev_error(None)


async def test_retryable_failure_retried_and_succeeds(db):
    data = await _seed_failed(db)
    task = data["task"]

    result = await dispatch_pending_tasks(db)

    await db.refresh(task)
    assert task.status == "queued"
    assert task.retry_count == 1
    assert task.error is None
    rows = await _runner_tasks(db, task.id)
    assert len(rows) == 1
    assert rows[0].type == "dev_task"
    assert rows[0].payload["dev_task_id"] == task.id
    assert result["retried"] == 1

    # 重复扫描不重复入队
    await dispatch_pending_tasks(db)
    assert len(await _runner_tasks(db, task.id)) == 1


@pytest.mark.parametrize(
    "error",
    [
        "claude -p 退出码 1: 模型调用失败 timeout",
        "claude 执行完但分支上没有新提交",
        "基线 main 已前进，自动 rebase 出现冲突，本次改动未推送",
        "MR 创建失败：403 Forbidden",
        "研发组 GitLab 配置缺失，无法建 MR（分支已推送）",
    ],
)
async def test_deterministic_failure_not_retried(db, error):
    data = await _seed_failed(db, error=error)
    task = data["task"]

    await dispatch_pending_tasks(db)

    await db.refresh(task)
    assert task.status == "failed"
    assert task.retry_count == 0
    assert task.error == error
    assert await _runner_tasks(db, task.id) == []


async def test_exhausted_retries_not_retried(db):
    data = await _seed_failed(db, retry_count=3)
    task = data["task"]

    await dispatch_pending_tasks(db)

    await db.refresh(task)
    assert task.status == "failed"
    assert task.retry_count == 3
    assert await _runner_tasks(db, task.id) == []


async def test_backoff_interval_respected(db):
    data = await _seed_failed(db, retry_count=1, age_minutes=15)
    task = data["task"]

    # 第 2 次重试需间隔 20 分钟：15 分钟还没到
    await dispatch_pending_tasks(db)
    await db.refresh(task)
    assert task.status == "failed"
    assert task.retry_count == 1
    assert await _runner_tasks(db, task.id) == []

    task.updated_at = utcnow() - timedelta(minutes=25)
    await db.commit()
    await dispatch_pending_tasks(db)
    await db.refresh(task)
    assert task.status == "queued"
    assert task.retry_count == 2
    assert len(await _runner_tasks(db, task.id)) == 1


@pytest.mark.parametrize("req_status", ["pool", "archived"])
async def test_pool_and_archived_skipped(db, req_status):
    data = await _seed_failed(db, req_status=req_status)
    task = data["task"]

    await dispatch_pending_tasks(db)

    await db.refresh(task)
    assert task.status == "failed"
    assert task.retry_count == 0
    assert await _runner_tasks(db, task.id) == []


async def test_running_or_active_runner_task_skipped(db):
    data = await _seed_failed(db)
    task = data["task"]
    active = RunnerTask(
        type="dev_task",
        payload={"dev_task_id": task.id},
        status="running",
        dev_task_id=task.id,
        requirement_id=data["req"].id,
    )
    db.add(active)
    await db.commit()

    await dispatch_pending_tasks(db)

    await db.refresh(task)
    assert task.status == "failed"
    assert task.retry_count == 0
    assert len(await _runner_tasks(db, task.id)) == 1


async def test_concurrent_scans_do_not_duplicate(db):
    data = await _seed_failed(db)
    task = data["task"]

    async with sessionmaker()() as s1, sessionmaker()() as s2:
        await asyncio.gather(dispatch_pending_tasks(s1), dispatch_pending_tasks(s2))

    await db.refresh(task)
    assert task.status == "queued"
    assert task.retry_count == 1
    assert len(await _runner_tasks(db, task.id)) == 1


async def test_exhausted_failure_reason_visible(db, monkeypatch):
    data = await _seed_failed(db, status="running", retry_count=3, age_minutes=60)
    task = data["task"]
    rt = RunnerTask(
        type="dev_task",
        payload={"dev_task_id": task.id},
        status="running",
        dev_task_id=task.id,
        requirement_id=data["req"].id,
    )
    db.add(rt)
    await db.commit()

    async def fake_notify(*args, **kwargs):
        return True

    monkeypatch.setattr("vega.routers.runner_api.notify", fake_notify)
    await _finish_dev_task(db, rt, TaskResultIn(status="failed", error=GIT_FETCH_ERR))
    await db.commit()

    await db.refresh(task)
    assert task.status == "failed"
    assert task.retry_count == 3
    assert GIT_FETCH_ERR in (task.error or "")
    assert "达到上限" in (task.error or "")
    assert len(await _runner_tasks(db, task.id)) == 1
