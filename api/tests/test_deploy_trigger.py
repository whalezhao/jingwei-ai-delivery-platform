"""部署事件 → 待测需求匹配 → 触发 QA → 汇总通知。

不依赖 GitLab/QA 服务：call_qa_run 与 notify 都由用例替换掉，
只验证匹配口径、幂等与收件人。
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest

from vega import deploy
from sqlalchemy import select, text

from vega.models import (
    DeployEvent,
    DevTask,
    NotifyLog,
    Requirement,
    RequirementSystem,
    System,
    SystemOwner,
    SystemQaOwner,
    utcnow,
)
from vega.terminal import NO_QA_TASK_REASON


def _uid() -> str:
    return uuid.uuid4().hex[:8]


async def _req_with_task(
    db, project, person, *, merged_ago_minutes: int = 60, status: str = "online"
) -> Requirement:
    req = Requirement(
        system_id=project.id,
        code=f"REQ-TEST-{_uid()}",
        title="部署触发测试",
        status=status,
        req_type="requirement",
        claimant_id=person.id,
    )
    db.add(req)
    await db.flush()
    db.add(
        DevTask(
            requirement_id=req.id,
            code=f"TASK-{req.code}-1",
            status="done",
            creator_id=person.id,
            merged_at=utcnow() - timedelta(minutes=merged_ago_minutes),
        )
    )
    await db.commit()
    return req


async def _event(db, project, *, environment="test", sha=None) -> DeployEvent:
    ev = DeployEvent(
        system_id=project.id,
        gitlab_project_id=project.gitlab_project_id,
        environment=environment,
        ref=project.mr_target_branch,
        sha=sha or _uid(),
        status="success",
        deployed_at=utcnow(),
    )
    db.add(ev)
    await db.commit()
    await db.refresh(ev)
    return ev


@pytest.fixture
def captured(monkeypatch):
    """拦掉对外调用：QA 发起与 octo 通知。"""
    calls = {"qa": [], "notify": []}

    async def fake_qa(requirement_id, environment, deploy_event_id):
        calls["qa"].append((requirement_id, environment, deploy_event_id))
        return "ok", None

    async def fake_notify(db, group, content, *, reason, mention=None):
        calls["notify"].append({"content": content, "reason": reason, "mention": mention})
        return True

    monkeypatch.setattr(deploy, "call_qa_run", fake_qa)
    monkeypatch.setattr(deploy, "notify", fake_notify)
    return calls


async def test_env_not_mapped_does_not_trigger(db, seeded, captured):
    project = seeded["project"]
    project.deploy_env_map = [{"gitlab": "prod", "qa": "生产"}]
    await db.commit()
    await _req_with_task(db, project, seeded["person"])
    ev = await _event(db, project, environment="test")

    result = await deploy.handle_deploy_event(db, ev.id)

    assert result["skipped"] == "env_not_mapped"
    assert captured["qa"] == []
    await db.refresh(ev)
    assert ev.handled_at is not None


async def test_merged_after_deploy_is_skipped(db, seeded, captured):
    project = seeded["project"]
    project.deploy_env_map = [{"gitlab": "test", "qa": "测试环境"}]
    await db.commit()
    await _req_with_task(db, project, seeded["person"], merged_ago_minutes=-10)  # 部署之后才合入
    ev = await _event(db, project)

    result = await deploy.handle_deploy_event(db, ev.id)

    assert "merged_after_deploy" in result["skipped"]
    assert captured["qa"] == []


async def test_pending_requirement_triggers_once_with_owners(db, seeded, captured):
    project = seeded["project"]
    project.deploy_env_map = [{"gitlab": "test", "qa": "测试环境"}]
    person = seeded["person"]
    db.add(SystemOwner(system_id=project.id, person_id=person.id))
    db.add(SystemQaOwner(system_id=project.id, person_id=person.id))
    await db.commit()
    req = await _req_with_task(db, project, person)
    ev = await _event(db, project)

    result = await deploy.handle_deploy_event(db, ev.id)

    assert result["triggered"] == [req.code]
    assert len(captured["qa"]) == 1
    assert captured["qa"][0][1] == "测试环境"
    # 汇总只发一条，收件人是测试负责人 + 系统负责人（同一个人去重）
    assert len(captured["notify"]) == 1
    assert captured["notify"][0]["reason"] == "deploy_autotest"
    assert [p.id for p in captured["notify"][0]["mention"]] == [person.id]

    # 同一事件再处理一次：已 handled，不再触发
    again = await deploy.handle_deploy_event(db, ev.id)
    assert again == {"skipped": "handled"}
    assert len(captured["qa"]) == 1


async def test_qa_error_is_reported_to_both_owners(db, seeded, monkeypatch):
    project = seeded["project"]
    project.deploy_env_map = [{"gitlab": "test", "qa": "测试环境"}]
    person = seeded["person"]
    db.add(SystemOwner(system_id=project.id, person_id=person.id))
    db.add(SystemQaOwner(system_id=project.id, person_id=person.id))
    await db.commit()
    await _req_with_task(db, project, person)
    ev = await _event(db, project)

    notes = []

    async def fake_qa(*a):
        return "error", "QA 不可达：connect refused"

    async def fake_notify(db, group, content, *, reason, mention=None):
        notes.append({"content": content, "reason": reason, "mention": mention})
        return True

    monkeypatch.setattr(deploy, "call_qa_run", fake_qa)
    monkeypatch.setattr(deploy, "notify", fake_notify)

    result = await deploy.handle_deploy_event(db, ev.id)

    assert result["errors"]
    assert [n["reason"] for n in notes] == ["deploy_autotest_failed"]
    assert [p.id for p in notes[0]["mention"]] == [person.id]

async def _add_related_system(db, group) -> System:
    svc = System(
        group_id=group.id,
        gitlab_project_id=uuid.uuid4().int % 100000,
        path="team/related",
        name="related",
        code_prefix="REL",
        default_branch="main",
        mr_target_branch="main",
        deploy_env_map=[{"gitlab": "test", "qa": "测试环境"}],
    )
    db.add(svc)
    await db.flush()
    return svc


async def _multi_sys_req(
    db, project, svc, person, *, status: str = "confirmed", merged_ago_minutes: int = 60
) -> Requirement:
    req = Requirement(
        system_id=project.id,
        code=f"REQ-MULTI-{_uid()}",
        title="多系统部署测试",
        status=status,
        req_type="requirement",
        claimant_id=person.id,
    )
    db.add(req)
    await db.flush()
    db.add_all(
        [
            RequirementSystem(requirement_id=req.id, system_id=project.id, role="primary"),
            RequirementSystem(requirement_id=req.id, system_id=svc.id, role="related"),
            DevTask(
                requirement_id=req.id,
                system_id=project.id,
                code=f"TASK-{req.code}-1",
                status="done",
                creator_id=person.id,
                merged_at=utcnow() - timedelta(minutes=merged_ago_minutes),
            ),
            DevTask(
                requirement_id=req.id,
                system_id=svc.id,
                code=f"TASK-{req.code}-2",
                status="done",
                creator_id=person.id,
                merged_at=utcnow() - timedelta(minutes=merged_ago_minutes),
            ),
        ]
    )
    await db.commit()
    return req


async def _event_for(db, system, *, environment="test") -> DeployEvent:
    ev = DeployEvent(
        system_id=system.id,
        gitlab_project_id=system.gitlab_project_id,
        environment=environment,
        ref=system.mr_target_branch,
        sha=_uid(),
        status="success",
        deployed_at=utcnow(),
    )
    db.add(ev)
    await db.commit()
    await db.refresh(ev)
    return ev


async def test_multi_system_not_triggered_until_all_systems_deployed(db, seeded, captured):
    project = seeded["project"]
    project.deploy_env_map = [{"gitlab": "test", "qa": "测试环境"}]
    svc = await _add_related_system(db, seeded["group"])
    await db.commit()
    req = await _multi_sys_req(db, project, svc, seeded["person"])

    ev1 = await _event_for(db, project)
    result = await deploy.handle_deploy_event(db, ev1.id)
    assert result["triggered"] == []
    assert req.code in result["skipped"].get("deploy_pending", [])
    assert captured["qa"] == []
    await db.refresh(ev1)
    assert ev1.handled_at is not None

    # 另一个系统也部署成功后，后续部署事件才触发
    ev2 = await _event_for(db, svc)
    result = await deploy.handle_deploy_event(db, ev2.id)
    assert result["triggered"] == [req.code]
    assert captured["qa"] == [(req.id, "测试环境", ev2.id)]


async def test_multi_system_triggers_once_all_deployed(db, seeded, captured):
    project = seeded["project"]
    project.deploy_env_map = [{"gitlab": "test", "qa": "测试环境"}]
    svc = await _add_related_system(db, seeded["group"])
    await db.commit()
    req = await _multi_sys_req(db, project, svc, seeded["person"])
    await _event_for(db, project)
    ev2 = await _event_for(db, svc)

    result = await deploy.handle_deploy_event(db, ev2.id)
    assert result["triggered"] == [req.code]


async def test_no_qa_task_notifies_owners_once_and_marks_online(db, seeded, monkeypatch):
    project = seeded["project"]
    project.deploy_env_map = [{"gitlab": "test", "qa": "测试环境"}]
    person = seeded["person"]
    svc = await _add_related_system(db, seeded["group"])
    # 两个系统的测试负责人是同一人：merge_mentions 必须去重
    db.add_all(
        [
            SystemQaOwner(system_id=project.id, person_id=person.id),
            SystemQaOwner(system_id=svc.id, person_id=person.id),
        ]
    )
    await db.commit()
    req = await _multi_sys_req(db, project, svc, person)
    await _event_for(db, project)
    ev = await _event_for(db, svc)

    calls = []

    async def fake_qa(requirement_id, environment, deploy_event_id):
        calls.append((requirement_id, environment, deploy_event_id))
        return "skip", "no_cases"

    notes = []

    async def fake_notify(db, group, content, *, reason, mention=None):
        notes.append({"content": content, "reason": reason, "mention": mention})
        return True

    monkeypatch.setattr(deploy, "call_qa_run", fake_qa)
    monkeypatch.setattr(deploy, "notify", fake_notify)
    monkeypatch.setattr("vega.terminal.notify", fake_notify)

    result = await deploy.handle_deploy_event(db, ev.id)
    assert result["triggered"] == []
    assert req.code in result["skipped"].get("no_test_task", [])
    assert len(calls) == 1
    task_notes = [n for n in notes if n["reason"] == NO_QA_TASK_REASON]
    assert len(task_notes) == 1
    note = task_notes[0]
    assert req.code in note["content"] and req.title in note["content"]
    assert "没有对应的测试任务" in note["content"]
    assert [p.id for p in note["mention"]] == [person.id]
    await db.refresh(req)
    assert req.status == "online"

    # 再来一次新部署事件：不重复调用 QA、不重复通知，终态保持
    ev2 = await _event_for(db, project)
    again = await deploy.handle_deploy_event(db, ev2.id)
    assert req.code in again["skipped"].get("no_test_task", [])
    assert len(calls) == 1
    assert len([n for n in notes if n["reason"] == NO_QA_TASK_REASON]) == 1
    logs = (
        await db.scalars(
            select(NotifyLog).where(NotifyLog.reason == NO_QA_TASK_REASON)
        )
    ).all()
    assert sum(1 for row in logs if req.code in row.content) == 1

    await deploy.reevaluate_pending_deployments(db)
    assert len([n for n in notes if n["reason"] == NO_QA_TASK_REASON]) == 1


async def test_existing_qa_task_not_misjudged_as_no_task(db, seeded, monkeypatch):
    project = seeded["project"]
    project.deploy_env_map = [{"gitlab": "test", "qa": "测试环境"}]
    person = seeded["person"]
    db.add(SystemQaOwner(system_id=project.id, person_id=person.id))
    await db.commit()
    req = await _req_with_task(db, project, person, status="confirmed")
    # 该需求已有 QA 测试任务记录：即使 QA 这次返回 no_cases 也不能走无任务终止分支
    await db.execute(
        text("CREATE TABLE IF NOT EXISTS qa_test_tasks (id TEXT, requirement_id INTEGER)")
    )
    await db.execute(
        text("INSERT INTO qa_test_tasks (id, requirement_id) VALUES (:id, :rid)"),
        {"id": f"tt-{_uid()}", "rid": req.id},
    )
    await db.commit()
    ev = await _event(db, project)

    calls = []

    async def fake_qa(requirement_id, environment, deploy_event_id):
        calls.append(requirement_id)
        return "skip", "no_cases"

    notes = []

    async def fake_notify(db, group, content, *, reason, mention=None):
        notes.append({"content": content, "reason": reason, "mention": mention})
        return True

    monkeypatch.setattr(deploy, "call_qa_run", fake_qa)
    monkeypatch.setattr(deploy, "notify", fake_notify)
    monkeypatch.setattr("vega.terminal.notify", fake_notify)

    result = await deploy.handle_deploy_event(db, ev.id)
    assert result["triggered"] == []
    assert req.code in result["skipped"].get("no_cases", [])
    assert not [n for n in notes if n["reason"] == NO_QA_TASK_REASON]
    await db.refresh(req)
    assert req.status != "online"


async def test_deferred_multi_system_reevaluated_after_all_systems_deployed(
    db, seeded, captured
):
    project = seeded["project"]
    project.deploy_env_map = [{"gitlab": "test", "qa": "测试环境"}]
    svc = await _add_related_system(db, seeded["group"])
    await db.commit()
    req = await _multi_sys_req(db, project, svc, seeded["person"])

    ev1 = await _event_for(db, project)
    first = await deploy.handle_deploy_event(db, ev1.id)
    assert req.code in first["skipped"].get("deploy_pending", [])
    assert captured["qa"] == []

    # 后续关联仓部署事件已落库（可能漏了 webhook 处理），轮询补评估后应触发
    ev2 = await _event_for(db, svc)
    stats = await deploy.reevaluate_pending_deployments(db, multi_system_only=True)
    assert stats["triggered"] == 1
    assert captured["qa"] == [(req.id, "测试环境", ev2.id)]
    # 防共享测试库后续轮询重复处理
    req.status = "archived"
    await db.commit()
