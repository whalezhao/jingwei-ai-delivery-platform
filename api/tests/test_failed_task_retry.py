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
from vega.jobs import FAILED_RETRY_MAX, dispatch_pending_tasks, is_retryable_dev_error
from vega.models import (
    DevGroup,
    DevTask,
    GroupMember,
    Person,
    PersonGitlabAccount,
    PlanReview,
    Requirement,
    RunnerNode,
    RunnerTask,
    System,
    utcnow,
)
from vega.queue import enqueue
from vega.routers.runner_api import _fail_orphan_tasks, _finish_dev_task
from vega.schemas import TaskResultIn
from vega.terminal import MR_CLOSED_MARK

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
        mr_target_branch="main",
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


async def _orphan_node(db) -> RunnerNode:
    node = RunnerNode(name=f"orphan-{uuid.uuid4().hex[:8]}", token_hash="x", status="online")
    db.add(node)
    await db.flush()
    return node


def test_error_classification():
    assert is_retryable_dev_error(GIT_FETCH_ERR)
    assert is_retryable_dev_error("RuntimeError: git clone 失败: Could not resolve host: gitlab.test")
    assert is_retryable_dev_error("提交失败：403 Forbidden")
    assert is_retryable_dev_error("Operation timed out after 300s")
    assert not is_retryable_dev_error("claude -p 退出码 1: model timeout")
    assert not is_retryable_dev_error("claude 执行完但分支上没有新提交")
    assert not is_retryable_dev_error("基线 main 已前进，自动 rebase 出现冲突，本次改动未推送")
    assert not is_retryable_dev_error("MR 创建失败：403 Forbidden")
    assert not is_retryable_dev_error("MR 创建失败：Client error '409 Conflict' for url 'http://gl/api'")
    assert not is_retryable_dev_error("MR 创建失败：409 Conflict")
    assert is_retryable_dev_error("MR 创建失败：All connection attempts failed")
    assert is_retryable_dev_error("MR 创建失败：ReadTimeout('timed out')")
    assert is_retryable_dev_error("MR 创建失败：ConnectTimeout")
    assert is_retryable_dev_error(
        "MR 创建失败：Server error '502 Bad Gateway' for url 'http://gl/api'"
    )
    assert is_retryable_dev_error("MR 创建失败：503 Service Unavailable")
    assert not is_retryable_dev_error(None)


async def test_retryable_mr_create_network_failure_retried(db):
    data = await _seed_failed(
        db, error="MR 创建失败：All connection attempts failed"
    )
    task = data["task"]

    result = await dispatch_pending_tasks(db)

    await db.refresh(task)
    assert task.status == "queued"
    assert task.retry_count == 1
    assert len(await _runner_tasks(db, task.id)) == 1
    assert result["retried"] == 1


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
    assert rows[0].payload.get("resume") is not True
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


async def test_orphan_dev_task_requeued(db):
    data = await _seed_failed(db, status="running", error=None)
    task = data["task"]
    node = await _orphan_node(db)
    old = RunnerTask(
        type="dev_task",
        payload={"dev_task_id": task.id},
        status="running",
        dev_task_id=task.id,
        requirement_id=data["req"].id,
        runner_id=node.id,
        runner_boot_id="boot-old",
    )
    db.add(old)
    await db.commit()

    assert await _fail_orphan_tasks(db, node.id, "boot-new") == 1

    await db.refresh(task)
    assert task.status == "queued"
    # 进程重启属于平台中断：不消耗重试次数，重新入队带 resume 让 runner 续跑现有 worktree
    assert task.retry_count == 0
    assert task.error is None
    rows = await _runner_tasks(db, task.id)
    assert len(rows) == 2
    old_row = next(r for r in rows if r.id == old.id)
    new_row = next(r for r in rows if r.id != old.id)
    assert old_row.status == "failed" and "runner 重启" in (old_row.error or "")
    assert new_row.status == "queued"
    assert new_row.payload["dev_task_id"] == task.id
    assert new_row.payload["branch"].startswith("feature/rty/")
    assert new_row.payload["base_branch"] == "main"
    assert new_row.payload.get("resume") is True


async def test_orphan_dev_task_exhausted_not_requeued(db):
    data = await _seed_failed(db, status="running", error=None, retry_count=FAILED_RETRY_MAX)
    task = data["task"]
    node = await _orphan_node(db)
    old = RunnerTask(
        type="dev_task",
        payload={"dev_task_id": task.id},
        status="running",
        dev_task_id=task.id,
        requirement_id=data["req"].id,
        runner_id=node.id,
        runner_boot_id="boot-old",
    )
    db.add(old)
    await db.commit()

    assert await _fail_orphan_tasks(db, node.id, "boot-new") == 1

    await db.refresh(task)
    assert task.status == "failed"
    assert task.retry_count == FAILED_RETRY_MAX
    assert "达到上限" in (task.error or "")
    rows = await _runner_tasks(db, task.id)
    assert len(rows) == 1 and rows[0].status == "failed"


async def test_orphan_plan_turn_stays_failed(db):
    data = await _seed_failed(db, status="failed", error=None)
    node = await _orphan_node(db)
    old = await enqueue(
        db,
        type="plan_turn",
        payload={"session_id": "sess-orphan", "prompt": "被打断的轮次"},
        requirement_id=data["req"].id,
    )
    await db.execute(
        RunnerTask.__table__.update()
        .where(RunnerTask.id == old.id)
        .values(status="running", runner_id=node.id, runner_boot_id="boot-old")
    )
    await db.commit()

    assert await _fail_orphan_tasks(db, node.id, "boot-new") == 1

    rows = list(
        (
            await db.scalars(
                select(RunnerTask).where(
                    RunnerTask.requirement_id == data["req"].id,
                    RunnerTask.type == "plan_turn",
                )
            )
        ).all()
    )
    assert len(rows) == 1
    assert rows[0].status == "failed" and "runner 重启" in (rows[0].error or "")


async def test_orphan_egm_review_requeued_in_place(db):
    """方案评审中断后原地回队：同一 task 行、plan_review 关联不断，旧 findings 清掉。"""
    data = await _seed_failed(db)
    node = await _orphan_node(db)
    req_id, node_id = data["req"].id, node.id
    review = PlanReview(
        requirement_id=req_id,
        status="running",
        report_md="上一次残留报告",
        findings=[{"title": "旧阻塞", "severity": "Blocker"}],
    )
    db.add(review)
    await db.flush()
    task = RunnerTask(
        type="egm_review",
        payload={
            "requirement_id": req_id,
            "egm_review_id": review.id,
            "review_mode": "light",
        },
        status="running",
        requirement_id=req_id,
        runner_id=node_id,
        runner_boot_id="boot-old",
        claimed_at=utcnow(),
        finished_at=utcnow(),
        error="旧错误",
    )
    db.add(task)
    await db.flush()
    review.runner_task_id = task.id
    await db.commit()
    task_id, review_id = task.id, review.id

    assert await _fail_orphan_tasks(db, node_id, "boot-new") == 1

    db.expire_all()
    row = await db.get(RunnerTask, task_id)
    assert row.status == "queued"
    assert row.runner_id is None and row.runner_boot_id is None
    assert row.claimed_at is None and row.finished_at is None and row.error is None
    assert row.payload["_orphan_retries"] == 1
    assert row.payload["egm_review_id"] == review_id
    rev = await db.get(PlanReview, review_id)
    assert rev.status == "running"
    assert rev.runner_task_id == task_id
    # 旧报告/旧 findings 不能留到重跑轮次，避免被当成本轮结论
    assert rev.report_md is None and rev.findings is None
    rows = (
        await db.scalars(
            select(RunnerTask).where(
                RunnerTask.requirement_id == req_id,
                RunnerTask.type == "egm_review",
            )
        )
    ).all()
    assert [r.id for r in rows] == [task_id]


async def test_orphan_egm_review_exhausted_fails_and_notifies(db, monkeypatch):
    """连续重启超过上限才失败：标 failed、收尾通知，重试次数记在 payload。"""
    from vega.routers import runner_api

    sent: list[dict] = []

    async def fake_notify(_db, _group, content, *, reason, mention=None):
        sent.append({"reason": reason, "content": content})
        return True

    monkeypatch.setattr(runner_api, "notify", fake_notify)

    data = await _seed_failed(db)
    node = await _orphan_node(db)
    req_id, node_id = data["req"].id, node.id
    review = PlanReview(requirement_id=req_id, status="running")
    db.add(review)
    await db.flush()
    task = RunnerTask(
        type="egm_review",
        payload={
            "requirement_id": req_id,
            "egm_review_id": review.id,
            "review_mode": "light",
        },
        status="running",
        requirement_id=req_id,
        runner_id=node_id,
        runner_boot_id="boot-old",
        claimed_at=utcnow(),
    )
    db.add(task)
    await db.flush()
    review.runner_task_id = task.id
    await db.commit()
    task_id, review_id = task.id, review.id

    for attempt, boot in enumerate(("boot-1", "boot-2"), start=1):
        assert await _fail_orphan_tasks(db, node_id, boot) == 1
        db.expire_all()
        row = await db.get(RunnerTask, task_id)
        assert row.status == "queued" and row.payload["_orphan_retries"] == attempt
        assert (await db.get(PlanReview, review_id)).status == "running"
        # 模拟新 runner 认领后再次重启
        row.status = "running"
        row.runner_id = node_id
        row.runner_boot_id = boot
        row.claimed_at = utcnow()
        await db.commit()

    assert await _fail_orphan_tasks(db, node_id, "boot-3") == 1
    db.expire_all()
    row = await db.get(RunnerTask, task_id)
    assert row.status == "failed" and "runner 重启" in (row.error or "")
    assert row.payload["_orphan_retries"] == 2
    rev = await db.get(PlanReview, review_id)
    assert rev.status == "failed" and "runner 重启" in (rev.report_md or "")
    assert sent and sent[-1]["reason"] == "egm_review_failed"


async def _seed_sibling(
    db,
    data,
    *,
    status: str = "done",
    rework_round: int = 0,
    merged_at=None,
    error: str | None = None,
    system_id: int | None = None,
) -> DevTask:
    sibling = DevTask(
        requirement_id=data["req"].id,
        system_id=system_id or data["project"].id,
        code=f"TASK-REQ-RTY-S-{uuid.uuid4().hex[:8]}",
        title="同需求任务",
        status=status,
        creator_id=data["person"].id,
        rework_round=rework_round,
        merged_at=merged_at,
        error=error,
    )
    db.add(sibling)
    await db.commit()
    return sibling


async def _backdate_task(db, task: DevTask, minutes: int = 60) -> None:
    old = utcnow() - timedelta(minutes=minutes)
    task.created_at = old
    task.updated_at = old
    await db.commit()


async def test_online_requirement_not_retried(db):
    data = await _seed_failed(db, req_status="online")
    task = data["task"]

    result = await dispatch_pending_tasks(db)

    await db.refresh(task)
    assert task.status == "failed"
    assert task.retry_count == 0
    assert await _runner_tasks(db, task.id) == []


async def test_retry_skipped_when_same_repo_merged_result_exists(db):
    data = await _seed_failed(db)
    task = data["task"]
    await _backdate_task(db, task)
    await _seed_sibling(db, data, status="done", merged_at=utcnow())

    result = await dispatch_pending_tasks(db)

    await db.refresh(task)
    assert task.status == "failed"
    assert task.retry_count == 0
    assert await _runner_tasks(db, task.id) == []


async def test_retry_skipped_when_same_repo_active_mr_exists(db):
    data = await _seed_failed(db)
    task = data["task"]
    await _backdate_task(db, task)
    await _seed_sibling(db, data, status="mr_created")

    await dispatch_pending_tasks(db)

    await db.refresh(task)
    assert task.status == "failed"
    assert task.retry_count == 0
    assert await _runner_tasks(db, task.id) == []


async def test_rework_round_failed_task_still_retried(db):
    data = await _seed_failed(db)
    task = data["task"]
    task.rework_round = 2
    await db.commit()
    await _backdate_task(db, task)
    # 首轮已合并不影响返工轮失败重试
    await _seed_sibling(
        db, data, status="done", rework_round=0, merged_at=utcnow() - timedelta(days=1)
    )

    result = await dispatch_pending_tasks(db)

    await db.refresh(task)
    assert task.status == "queued"
    assert task.retry_count == 1
    assert result["retried"] == 1


async def test_retry_skipped_when_higher_rework_round_exists(db):
    data = await _seed_failed(db)
    task = data["task"]
    await _backdate_task(db, task)
    # 更高轮次任务即使是已关闭 MR（无合并结果），旧轮 failed 也不再重试
    await _seed_sibling(
        db, data, status="done", rework_round=1, error=MR_CLOSED_MARK, merged_at=None
    )

    await dispatch_pending_tasks(db)

    await db.refresh(task)
    assert task.status == "failed"
    assert task.retry_count == 0
    assert await _runner_tasks(db, task.id) == []


async def test_retry_allowed_when_merged_result_precedes_task_creation(db):
    data = await _seed_failed(db)
    task = data["task"]
    merged = utcnow() - timedelta(hours=2)
    sibling = await _seed_sibling(db, data, status="done", merged_at=merged)
    sibling.updated_at = merged
    await db.commit()

    result = await dispatch_pending_tasks(db)

    await db.refresh(task)
    assert task.status == "queued"
    assert task.retry_count == 1
    assert result["retried"] == 1


async def test_retry_allowed_when_other_repo_merged(db):
    data = await _seed_failed(db)
    task = data["task"]
    await _backdate_task(db, task)
    other = System(
        group_id=data["group"].id,
        gitlab_project_id=uuid.uuid4().int % 10_000_000,
        path=f"team/retry-other-{uuid.uuid4().hex[:8]}",
        name="retry-other",
        code_prefix="RTY",
        default_branch="main",
        mr_target_branch="main",
    )
    db.add(other)
    await db.flush()
    await _seed_sibling(db, data, status="done", merged_at=utcnow(), system_id=other.id)

    result = await dispatch_pending_tasks(db)

    await db.refresh(task)
    assert task.status == "queued"
    assert task.retry_count == 1
    assert result["retried"] == 1
