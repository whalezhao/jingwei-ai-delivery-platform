"""分支基准统一、分支配置防呆、空 MR 防线与 no_change 收尾。"""

from __future__ import annotations

import uuid

import httpx
import pytest
from sqlalchemy import select

from vega.bug_feedback import mr_target_branch, task_base_branch
from vega.gitlab import GitlabClient
from vega.models import DevTask, Requirement, RunnerTask
from vega.routers.runner_api import _finish_dev_task
from vega.routers.tasks import enqueue_dev_task
from vega.schemas import TaskResultIn


def _patch_refs(monkeypatch, branches: list[str], tags: list[str] | None = None) -> None:
    async def fake_branches(self, client, project_id):
        return [{"name": n} for n in branches]

    async def fake_tags(self, client, project_id):
        return [{"name": n} for n in (tags or [])]

    monkeypatch.setattr(GitlabClient, "list_branches", fake_branches)
    monkeypatch.setattr(GitlabClient, "list_tags", fake_tags)


def _system_payload(group_id: int, **extra) -> dict:
    return {
        "group_id": group_id,
        "gitlab_project_id": uuid.uuid4().int % 5_000_000 + 3_000_000,
        "path": f"team/branch-{uuid.uuid4().hex[:6]}",
        "name": f"分支系统-{uuid.uuid4().hex[:6]}",
        "code_prefix": "BR",
        **extra,
    }


# ---------- F3: task_base_branch 与 MR 目标同源 ----------


def test_task_base_branch_falls_back_to_mr_target_and_prefers_dev_base():
    from vega.models import Requirement as Req, System

    project = System(
        id=9001,
        default_branch="master",
        mr_target_branch="nightly",
        dev_base_branch=None,
    )
    req = Req(title="普通需求")
    assert mr_target_branch(req, project) == "nightly"
    assert task_base_branch(req, project) == "nightly"

    project.dev_base_branch = "develop"
    assert task_base_branch(req, project) == "develop"

    project.mr_target_branch = ""
    assert mr_target_branch(req, project) == "master"
    assert task_base_branch(req, project) == "develop"

    project.dev_base_branch = None
    assert task_base_branch(req, project) == "master"


# ---------- F3: 系统保存分支/tag 校验 ----------


async def test_system_save_rejects_missing_target_branch(admin_client, seeded, monkeypatch):
    _patch_refs(monkeypatch, ["master"], [])
    r = await admin_client.post(
        "/api/systems",
        json=_system_payload(
            seeded["group"].id,
            default_branch="master",
            mr_target_branch="nightly_test",
        ),
    )
    assert r.status_code == 400, r.text
    assert "nightly_test" in r.text and "不存在" in r.text


async def test_system_save_allows_base_target_divergence_and_tag_base(
    admin_client, seeded, monkeypatch
):
    _patch_refs(monkeypatch, ["master", "develop", "nightly"], ["v1.0"])
    # AI 开发基准分支允许与 MR 目标分支不一致（无需环境变量）
    r = await admin_client.post(
        "/api/systems",
        json=_system_payload(
            seeded["group"].id,
            default_branch="master",
            mr_target_branch="nightly",
            dev_base_branch="develop",
        ),
    )
    assert r.status_code == 200, r.text
    assert r.json()["dev_base_branch"] == "develop"

    # tag 也可以作为开发基准
    r = await admin_client.post(
        "/api/systems",
        json=_system_payload(
            seeded["group"].id,
            default_branch="master",
            mr_target_branch="nightly",
            dev_base_branch="v1.0",
        ),
    )
    assert r.status_code == 200, r.text
    assert r.json()["dev_base_branch"] == "v1.0"

    # tag 不存在同样拒绝
    r = await admin_client.post(
        "/api/systems",
        json=_system_payload(
            seeded["group"].id,
            default_branch="master",
            mr_target_branch="nightly",
            dev_base_branch="v9.9",
        ),
    )
    assert r.status_code == 400, r.text
    assert "v9.9" in r.text


async def test_system_save_update_validates_branch_fields(admin_client, seeded, monkeypatch):
    _patch_refs(monkeypatch, ["master", "develop", "nightly"])
    created = await admin_client.post(
        "/api/systems",
        json=_system_payload(seeded["group"].id, default_branch="master", mr_target_branch="nightly"),
    )
    assert created.status_code == 200, created.text
    sid = created.json()["id"]

    # 只改名称不触碰分支字段：不要求 GitLab 校验（即使 GitLab 挂了也能改）
    async def boom(self, client, project_id):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(GitlabClient, "list_branches", boom)
    r = await admin_client.put(f"/api/systems/{sid}", json={"name": "改名"})
    assert r.status_code == 200, r.text

    # 改分支字段时才校验，且 GitLab 不可用返回 400 而非静默通过
    r = await admin_client.put(f"/api/systems/{sid}", json={"mr_target_branch": "nightly_test"})
    assert r.status_code == 400, r.text
    assert "无法校验" in r.text
    assert (await admin_client.get(f"/api/systems?group_id={seeded['group'].id}")).status_code == 200


# ---------- F3: 入队前分支配置校验 + expect_change ----------


async def test_enqueue_dev_task_branch_mismatch_allowed(db, seeded):
    project = seeded["project"]
    project.dev_base_branch = "develop"
    project.mr_target_branch = "nightly"
    suffix = uuid.uuid4().hex[:8]
    req = Requirement(
        system_id=project.id,
        code=f"REQ-BR-{suffix}",
        title="分支基准不同",
        status="confirmed",
    )
    db.add(req)
    await db.flush()
    task = DevTask(
        requirement_id=req.id,
        system_id=project.id,
        code=f"TASK-REQ-BR-{suffix}-1",
        status="pending",
        creator_id=seeded["person"].id,
    )
    db.add(task)
    await db.flush()

    branch, err = await enqueue_dev_task(db, task, req, project, seeded["group"])
    assert err is None and branch
    rt = await db.scalar(
        select(RunnerTask)
        .where(RunnerTask.dev_task_id == task.id)
        .order_by(RunnerTask.id.desc())
    )
    assert rt and rt.payload["base_branch"] == "develop"

    await db.delete(rt)
    await db.delete(task)
    await db.delete(req)
    project.dev_base_branch = None
    project.mr_target_branch = "nightly"
    await db.commit()


async def test_enqueue_dev_task_tag_base_with_divergent_target_allowed(
    db, seeded, monkeypatch
):
    """dev_base_branch 指向 tag（PR #87 的独立基准）时不因与 MR 目标不同而阻断。"""

    async def fake_tags(self, client, project_id):
        return [{"name": "1.7.8"}]

    monkeypatch.setattr(GitlabClient, "list_tags", fake_tags)
    project = seeded["project"]
    project.dev_base_branch = "1.7.8"
    project.mr_target_branch = "nightly_test"
    suffix = uuid.uuid4().hex[:8]
    req = Requirement(
        system_id=project.id,
        code=f"REQ-TAG-{suffix}",
        title="tag 基准",
        status="confirmed",
    )
    db.add(req)
    await db.flush()
    task = DevTask(
        requirement_id=req.id,
        system_id=project.id,
        code=f"TASK-REQ-TAG-{suffix}-1",
        status="pending",
        creator_id=seeded["person"].id,
    )
    db.add(task)
    await db.flush()

    branch, err = await enqueue_dev_task(db, task, req, project, seeded["group"])
    assert err is None and branch
    rt = await db.scalar(
        select(RunnerTask).where(RunnerTask.dev_task_id == task.id).order_by(RunnerTask.id.desc())
    )
    assert rt and rt.payload["base_branch"] == "1.7.8"

    await db.delete(rt)
    await db.delete(task)
    await db.delete(req)
    project.dev_base_branch = None
    project.mr_target_branch = "nightly"
    await db.commit()


async def test_enqueue_dev_task_expect_change_from_plan_scope(db, seeded):
    project = seeded["project"]
    suffix = uuid.uuid4().hex[:8]
    plan_no_change = (
        "## 3. 改动点（按仓库）\n"
        "### team/repo\n"
        "**是否有改动**：否\n"
        "本仓无需修改。\n"
    )
    req = Requirement(
        system_id=project.id,
        code=f"REQ-EXP-{suffix}",
        title="无改动仓",
        status="confirmed",
        plan_md=plan_no_change,
    )
    db.add(req)
    await db.flush()
    task = DevTask(
        requirement_id=req.id,
        system_id=project.id,
        code=f"TASK-REQ-EXP-{suffix}-1",
        status="pending",
        creator_id=seeded["person"].id,
    )
    db.add(task)
    await db.flush()

    branch, err = await enqueue_dev_task(db, task, req, project, seeded["group"])
    assert err is None and branch
    rt = await db.scalar(
        select(RunnerTask)
        .where(RunnerTask.dev_task_id == task.id)
        .order_by(RunnerTask.id.desc())
    )
    assert rt and rt.payload["expect_change"] is False

    # 未知（方案没写改动点节）沿用旧行为 expect_change=True
    req2 = Requirement(
        system_id=project.id,
        code=f"REQ-EXP2-{suffix}",
        title="未知仓",
        status="confirmed",
        plan_md="没有按仓改动节",
    )
    db.add(req2)
    await db.flush()
    task2 = DevTask(
        requirement_id=req2.id,
        system_id=project.id,
        code=f"TASK-REQ-EXP2-{suffix}-1",
        status="pending",
        creator_id=seeded["person"].id,
    )
    db.add(task2)
    await db.flush()
    branch2, err2 = await enqueue_dev_task(db, task2, req2, project, seeded["group"])
    assert err2 is None and branch2
    rt2 = await db.scalar(
        select(RunnerTask)
        .where(RunnerTask.dev_task_id == task2.id)
        .order_by(RunnerTask.id.desc())
    )
    assert rt2 and rt2.payload["expect_change"] is True

    # 清理本用例入队的任务与数据
    for t in (await db.scalars(select(RunnerTask).where(RunnerTask.dev_task_id.in_([task.id, task2.id])))).all():
        await db.delete(t)
    await db.delete(task2)
    await db.delete(task)
    await db.delete(req2)
    await db.delete(req)
    await db.commit()


# ---------- F3: _finish_dev_task no_change 与 MR 前置防线 ----------


async def _seed_dev(db, seeded, suffix: str):
    req = Requirement(
        system_id=seeded["project"].id,
        code=f"REQ-FIN-{suffix}",
        title="收尾防线",
        status="confirmed",
    )
    db.add(req)
    await db.flush()
    dev = DevTask(
        requirement_id=req.id,
        system_id=seeded["project"].id,
        code=f"TASK-REQ-FIN-{suffix}-1",
        status="running",
        creator_id=seeded["person"].id,
        branch=f"feature/fin/{suffix}",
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
    return req, dev, rt


async def test_finish_dev_task_no_change_done_without_mr_or_alert(db, seeded, monkeypatch):
    suffix = uuid.uuid4().hex[:8]
    req, dev, rt = await _seed_dev(db, seeded, suffix)

    async def boom(*a, **k):
        raise AssertionError("no_change 不应创建 MR / 发通知")

    monkeypatch.setattr(GitlabClient, "create_mr", boom)
    monkeypatch.setattr(GitlabClient, "branch_exists", boom)
    monkeypatch.setattr("vega.routers.runner_api.notify", boom)

    await _finish_dev_task(
        db, rt, TaskResultIn(status="done", data={"status": "no_change", "branch": ""})
    )
    await db.commit()
    await db.refresh(dev)
    assert dev.status == "done" and dev.error is None
    assert dev.mr_iid is None and dev.mr_url is None
    assert dev.branch == f"feature/fin/{suffix}"  # 不覆盖已设置字段


async def test_finish_dev_task_target_missing_failed_and_notified(db, seeded, monkeypatch):
    suffix = uuid.uuid4().hex[:8]
    req, dev, rt = await _seed_dev(db, seeded, suffix)
    sent: list[dict] = []

    async def fake_notify(db, group, content, *, reason, mention=None):
        sent.append({"content": content, "reason": reason})
        return True

    async def no_compare(self, *a, **k):
        raise AssertionError("目标分支不存在时不应 compare")

    async def fake_branch_exists(self, client, project_id, branch):
        return False

    async def no_create(self, *a, **k):
        raise AssertionError("目标分支不存在时不应创建 MR")

    monkeypatch.setattr("vega.routers.runner_api.notify", fake_notify)
    monkeypatch.setattr(GitlabClient, "branch_exists", fake_branch_exists)
    monkeypatch.setattr(GitlabClient, "compare_refs", no_compare)
    monkeypatch.setattr(GitlabClient, "create_mr", no_create)

    await _finish_dev_task(
        db, rt, TaskResultIn(status="done", data={"status": "pushed", "branch": dev.branch})
    )
    await db.commit()
    await db.refresh(dev)
    assert dev.status == "failed"
    assert dev.error == "MR 目标分支 nightly 不存在，无法创建 MR"
    assert dev.mr_iid is None
    assert sent and sent[0]["reason"] == "mr_failed"


@pytest.mark.parametrize(
    "compare_result",
    [
        {"commits": [], "diffs": [{"new_path": "api/a.py"}]},
        {"commits": [{"id": "x"}], "diffs": []},
    ],
)
async def test_finish_dev_task_empty_mr_failed_and_notified(
    db, seeded, monkeypatch, compare_result
):
    suffix = uuid.uuid4().hex[:8]
    req, dev, rt = await _seed_dev(db, seeded, suffix)
    sent: list[dict] = []

    async def fake_notify(db, group, content, *, reason, mention=None):
        sent.append({"content": content, "reason": reason})
        return True

    async def fake_branch_exists(self, client, project_id, branch):
        return True

    async def fake_compare(self, client, project_id, from_ref, to_ref):
        return compare_result

    async def no_create(self, *a, **k):
        raise AssertionError("空 MR 不应创建 MR")

    monkeypatch.setattr("vega.routers.runner_api.notify", fake_notify)
    monkeypatch.setattr(GitlabClient, "branch_exists", fake_branch_exists)
    monkeypatch.setattr(GitlabClient, "compare_refs", fake_compare)
    monkeypatch.setattr(GitlabClient, "create_mr", no_create)

    await _finish_dev_task(
        db, rt, TaskResultIn(status="done", data={"status": "pushed", "branch": dev.branch})
    )
    await db.commit()
    await db.refresh(dev)
    assert dev.status == "failed"
    assert dev.error == "MR 无可合入改动（0 提交或 0 文件差异）"
    assert dev.mr_iid is None
    assert sent and sent[0]["reason"] == "mr_failed"