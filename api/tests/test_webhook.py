"""webhook：secret 校验 / push 播报 / pipeline 失败走 LLM 分析（mock）。"""

from __future__ import annotations

from vega.gitlab import GitlabClient
from vega.llm_client import ask_llm
from vega.models import NotifyLog, Person


async def _secret(client, seeded) -> str:
    from sqlalchemy import select

    from vega.db import sessionmaker

    async with sessionmaker()() as s:
        from vega.models import DevGroup

        g = await s.get(DevGroup, seeded["group"].id)
        return g.webhook_secret


async def test_webhook_secret_rejected(client, seeded):
    r = await client.post(
        "/webhooks/gitlab",
        json={},
        headers={"X-Gitlab-Event": "Push Hook", "X-Gitlab-Token": "wrong"},
    )
    assert r.status_code == 403


async def test_push_event_silent_but_stored(client, db, seeded):
    secret = await _secret(client, seeded)
    u, e = seeded["person"].gitlab_username, seeded["person"].gitlab_email
    r = await client.post(
        "/webhooks/gitlab",
        json={
            "project_id": seeded["project"].gitlab_project_id,
            "user_name": u,
            "user_email": e,
            "ref": "refs/heads/feature/x",
            "total_commits_count": 2,
            "after": "abc123",
        },
        headers={"X-Gitlab-Event": "Push Hook", "X-Gitlab-Token": secret},
    )
    assert r.status_code == 200, r.text

    from sqlalchemy import select

    from vega.models import GitlabEvent

    logs = (
        await db.scalars(
            select(NotifyLog).where(
                NotifyLog.reason == "push", NotifyLog.group_id == seeded["group"].id
            )
        )
    ).all()
    assert logs == []  # 推送不再播报
    ev = await db.scalar(select(GitlabEvent).where(GitlabEvent.event_type == "Push Hook"))
    assert ev is not None  # 事件仍然落库


async def test_mr_open_silent(client, db, seeded):
    secret = await _secret(client, seeded)
    r = await client.post(
        "/webhooks/gitlab",
        json={
            # 真实 MR hook 没有顶层 project_id：项目 id 只在 project.id（13.12 实测）
            "project": {"id": seeded["project"].gitlab_project_id, "path_with_namespace": seeded["project"].path},
            "author": {"username": seeded["person"].gitlab_username, "name": "张三", "email": seeded["person"].gitlab_email},
            "object_attributes": {
                "iid": 5,
                "action": "open",
                "title": "新功能",
                "source_branch": "feature/x",
                "target_branch": "nightly",
            },
        },
        headers={"X-Gitlab-Event": "Merge Request Hook", "X-Gitlab-Token": secret},
    )
    assert r.status_code == 200
    from sqlalchemy import select

    logs = (await db.scalars(select(NotifyLog).where(NotifyLog.reason == "mr_opened"))).all()
    assert logs == []  # 新 MR 不再单独播报


async def test_mr_close_marks_task_and_notifies(client, db, seeded):
    """人工关闭 MR：当场收尾任务并播报（不再等 10 分钟轮询，也不会静默）。"""
    secret = await _secret(client, seeded)
    from sqlalchemy import select

    from vega.models import DevTask, NotifyLog, SystemOwner, Requirement

    owner = Person(name="项目负责人丙", octo_uid="uid-close-owner")
    db.add(owner)
    await db.flush()
    db.add(SystemOwner(system_id=seeded["project"].id, person_id=owner.id))
    req = Requirement(system_id=seeded["project"].id, code="REQ-CLOSE-1", title="关闭需求", status="claimed")
    db.add(req)
    await db.flush()
    task = DevTask(
        requirement_id=req.id,
        code="TASK-CLOSE-1",
        status="mr_created",
        creator_id=seeded["person"].id,
        mr_iid=7,
        mr_url="http://gitlab.test/team/repo/-/merge_requests/7",
    )
    db.add(task)
    await db.commit()

    r = await client.post(
        "/webhooks/gitlab",
        json={
            "project": {"id": seeded["project"].gitlab_project_id, "path_with_namespace": seeded["project"].path},
            "object_attributes": {"iid": 7, "action": "close", "title": "关闭"},
        },
        headers={"X-Gitlab-Event": "Merge Request Hook", "X-Gitlab-Token": secret},
    )
    assert r.status_code == 200, r.text

    log = (
        await db.scalars(select(NotifyLog).where(NotifyLog.reason == "mr_closed").order_by(NotifyLog.id.desc()))
    ).first()
    assert log and "MR 被关闭" in log.content and "uid-close-owner" in log.mentioned_uids
    await db.refresh(task)
    assert task.status == "done" and (task.error or "").startswith("MR 被关闭")

    # 重复的 close 事件不再打扰（幂等）
    await client.post(
        "/webhooks/gitlab",
        json={
            "project": {"id": seeded["project"].gitlab_project_id},
            "object_attributes": {"iid": 7, "action": "close"},
        },
        headers={"X-Gitlab-Event": "Merge Request Hook", "X-Gitlab-Token": secret},
    )
    n = len((await db.scalars(select(NotifyLog).where(NotifyLog.reason == "mr_closed"))).all())
    assert n == 1


async def test_pipeline_failed_triggers_llm_analysis(client, db, seeded, monkeypatch):
    secret = await _secret(client, seeded)

    async def fake_pipeline_jobs(self, client_, system_id, pipeline_id):
        return [{"id": 99, "name": "build", "stage": "build", "status": "failed"}]

    async def fake_trace(self, client_, system_id, job_id):
        return "npm ERR! missing script build\nexit 1"

    async def fake_ask_llm(prompt, **kw):
        assert "npm ERR" in prompt
        return "根因：package.json 缺少 build 脚本。建议：1. 补 scripts.build"

    monkeypatch.setattr(GitlabClient, "pipeline_jobs", fake_pipeline_jobs)
    monkeypatch.setattr(GitlabClient, "job_trace", fake_trace)
    monkeypatch.setattr("vega.jobs.ask_llm", fake_ask_llm)

    r = await client.post(
        "/webhooks/gitlab",
        json={
            # Pipeline hook 同样只有 project.id
            "project": {"id": seeded["project"].gitlab_project_id, "path_with_namespace": seeded["project"].path},
            "user": {"username": seeded["person"].gitlab_username, "name": "张三", "email": seeded["person"].gitlab_email},
            "object_attributes": {"id": 31, "status": "failed", "ref": "feature/x", "sha": "deadbeef99"},
        },
        headers={"X-Gitlab-Event": "Pipeline Hook", "X-Gitlab-Token": secret},
    )
    assert r.status_code == 200, r.text

    from sqlalchemy import select

    log = (
        await db.scalars(select(NotifyLog).where(NotifyLog.reason == "ci_failed").order_by(NotifyLog.id.desc()))
    ).first()
    assert log and "CI 失败" in log.content and "build 脚本" in log.content

    # success 静默
    r = await client.post(
        "/webhooks/gitlab",
        json={
            "project": {"id": seeded["project"].gitlab_project_id, "path_with_namespace": seeded["project"].path},
            "user": {"username": seeded["person"].gitlab_username},
            "object_attributes": {"id": 32, "status": "success", "ref": "feature/x", "sha": "ab12"},
        },
        headers={"X-Gitlab-Event": "Pipeline Hook", "X-Gitlab-Token": secret},
    )
    assert r.status_code == 200
    n_ok = len((await db.scalars(select(NotifyLog).where(NotifyLog.reason == "ci_failed"))).all())
    assert n_ok == 1


def test_deploy_sha_fallback_order():
    from vega.routers.webhooks import _deploy_sha

    full = "511b0abc6f14b7ba8fe7c059c7712c660c078b90"
    url = f"https://git.cisdigital.cn/team/repo/-/commit/{full}"
    assert _deploy_sha({"sha": "payload"}, {"sha": "deployable"}) == "deployable"
    assert _deploy_sha({"sha": "payload", "commit_url": url}, {}) == "payload"
    assert _deploy_sha({"commit_url": url, "short_sha": "511b0abc"}, {}) == full
    assert _deploy_sha({"short_sha": "511b0abc"}, {}) == "511b0abc"
    assert _deploy_sha({"commit_url": f"{url}?w=1", "short_sha": "511b0abc"}, {}) == full


async def _seed_online_req(db, project, person):
    from datetime import timedelta

    from vega.models import DevTask, Requirement, utcnow

    req = Requirement(
        system_id=project.id,
        code="REQ-DEPLOY-REAL",
        title="部署兜底触发",
        status="online",
        claimant_id=person.id,
    )
    db.add(req)
    await db.flush()
    db.add(
        DevTask(
            requirement_id=req.id,
            code="TASK-DEPLOY-REAL-1",
            status="done",
            creator_id=person.id,
            merged_at=utcnow() - timedelta(minutes=10),
        )
    )
    await db.commit()
    return req


async def test_deploy_webhook_real_payload_fallback_sha_and_ref(client, db, seeded, monkeypatch):
    """13.12 真实 Deployment Hook：无 deployable/ref/sha，只有 commit_url + short_sha。

    sha 从 commit_url 补全、ref 由 GitLab 部署记录反查，最终仍需落 DeployEvent 并触发 QA。
    """
    from sqlalchemy import select

    from vega import deploy
    from vega.models import DeployEvent

    secret = await _secret(client, seeded)
    project = seeded["project"]
    project.deploy_env_map = [{"gitlab": "test", "qa": "测试环境"}]
    await db.commit()
    req = await _seed_online_req(db, project, seeded["person"])

    full_sha = "511b0abc6f14b7ba8fe7c059c7712c660c078b90"
    seen: dict = {}

    async def fake_list_deployments(self, client_, project_id, **params):
        seen["params"] = params
        return [
            {
                "id": 1,
                "status": "success",
                "sha": full_sha,
                "ref": "nightly",
                "environment": {"name": "test"},
            }
        ]

    async def fake_commit_branches(self, client_, project_id, sha):
        raise AssertionError("部署记录已给出 ref，不应再查提交分支")

    qa_calls: list[tuple] = []

    async def fake_qa(requirement_id, environment, deploy_event_id):
        qa_calls.append((requirement_id, environment, deploy_event_id))
        return "ok", None

    async def fake_notify(*_a, **_k):
        return True

    monkeypatch.setattr(GitlabClient, "list_deployments", fake_list_deployments)
    monkeypatch.setattr(GitlabClient, "commit_branches", fake_commit_branches)
    monkeypatch.setattr(deploy, "call_qa_run", fake_qa)
    monkeypatch.setattr(deploy, "notify", fake_notify)

    payload = {
        "object_kind": "deployment",
        "status": "success",
        "status_changed_at": "2026-12-17 23:23:06 +0800",
        "deployable_id": None,
        "deployable_url": None,
        "environment": "test",
        "short_sha": "511b0abc",
        "project": {"id": project.gitlab_project_id},
        "commit_url": f"https://git.cisdigital.cn/team/repo/-/commit/{full_sha}",
        "commit_title": "feat: deploy fallback",
    }
    headers = {"X-Gitlab-Event": "Deployment Hook", "X-Gitlab-Token": secret}
    r = await client.post("/webhooks/gitlab", json=payload, headers=headers)
    assert r.status_code == 200, r.text
    assert seen["params"].get("environment") == "test"

    ev = await db.scalar(select(DeployEvent).where(DeployEvent.sha == full_sha))
    assert ev is not None
    assert ev.system_id == project.id and ev.environment == "test"
    assert ev.ref == "nightly"
    assert ev.handled_at is not None
    assert qa_calls == [(req.id, "测试环境", ev.id)]

    # 重复事件幂等：不新增 DeployEvent，也不再触发 QA
    r = await client.post("/webhooks/gitlab", json=payload, headers=headers)
    assert r.status_code == 200
    events = (await db.scalars(select(DeployEvent).where(DeployEvent.sha == full_sha))).all()
    assert len(events) == 1
    assert qa_calls == [(req.id, "测试环境", ev.id)]


async def test_deploy_webhook_ref_falls_back_to_commit_branches(client, db, seeded, monkeypatch):
    from sqlalchemy import select

    from vega.models import DeployEvent

    secret = await _secret(client, seeded)
    project = seeded["project"]

    async def fake_list_deployments(self, client_, project_id, **params):
        return [
            {
                "id": 2,
                "status": "success",
                "sha": "511b0abc6f14b7ba8fe7c059c7712c660c078b90",
                "ref": "",
                "environment": {"name": "test"},
            }
        ]

    async def fake_commit_branches(self, client_, project_id, sha):
        return [
            {"type": "tag", "name": "v1.0"},
            {"type": "branch", "name": "nightly"},
        ]

    monkeypatch.setattr(GitlabClient, "list_deployments", fake_list_deployments)
    monkeypatch.setattr(GitlabClient, "commit_branches", fake_commit_branches)

    r = await client.post(
        "/webhooks/gitlab",
        json={
            "object_kind": "deployment",
            "status": "success",
            "environment": "test",
            "short_sha": "511b0abc",
            "project": {"id": project.gitlab_project_id},
            "commit_url": "https://git.cisdigital.cn/team/repo/-/commit/511b0abc6f14b7ba8fe7c059c7712c660c078b90",
        },
        headers={"X-Gitlab-Event": "Deployment Hook", "X-Gitlab-Token": secret},
    )
    assert r.status_code == 200, r.text

    ev = await db.scalar(
        select(DeployEvent).where(DeployEvent.sha == "511b0abc6f14b7ba8fe7c059c7712c660c078b90")
    )
    assert ev is not None and ev.ref == "nightly"


async def test_deploy_webhook_unresolved_ref_still_skipped(client, db, seeded, monkeypatch):
    """反查不到允许分支（或 GitLab 不可用）时跳过，不放宽分支校验。"""
    from sqlalchemy import select

    from vega.models import DeployEvent

    secret = await _secret(client, seeded)
    project = seeded["project"]

    async def fake_list_deployments(self, client_, project_id, **params):
        return []

    async def fake_commit_branches(self, client_, project_id, sha):
        return [{"type": "branch", "name": "feature/not-allowed"}]

    monkeypatch.setattr(GitlabClient, "list_deployments", fake_list_deployments)
    monkeypatch.setattr(GitlabClient, "commit_branches", fake_commit_branches)

    r = await client.post(
        "/webhooks/gitlab",
        json={
            "object_kind": "deployment",
            "status": "success",
            "environment": "test",
            "short_sha": "511b0abc",
            "project": {"id": project.gitlab_project_id},
            "commit_url": "https://git.cisdigital.cn/team/repo/-/commit/511b0abc6f14b7ba8fe7c059c7712c660c078b90",
        },
        headers={"X-Gitlab-Event": "Deployment Hook", "X-Gitlab-Token": secret},
    )
    assert r.status_code == 200, r.text
    events = (
        await db.scalars(select(DeployEvent).where(DeployEvent.system_id == project.id))
    ).all()
    assert events == []
