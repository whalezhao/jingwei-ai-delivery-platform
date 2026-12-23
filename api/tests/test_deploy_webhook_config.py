"""部署 hook 自动配置：订阅 deployment_events、已存在 hook 幂等更新、扫描不重置为 false。"""

from __future__ import annotations

import json

import httpx

from vega import jobs as jobs_mod
from vega.gitlab import GitlabClient


async def test_ensure_webhook_subscribes_deployment_events_on_create():
    posted: list[dict] = []
    hook_url = "https://api.test/webhooks/gitlab"

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET" and req.url.path.endswith("/hooks"):
            return httpx.Response(200, json=[])
        if req.method == "POST" and req.url.path.endswith("/hooks"):
            body = json.loads(req.content)
            posted.append(body)
            return httpx.Response(201, json={"id": 1, **body})
        raise AssertionError(f"unexpected request {req.method} {req.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        created = await GitlabClient("https://gl.test", "t").ensure_webhook(
            c, 9, hook_url, "secret", ["push", "merge_request", "pipeline", "deployment"]
        )
    assert created is True
    assert len(posted) == 1
    body = posted[0]
    assert body["url"] == hook_url and body["token"] == "secret"
    assert body["deployment_events"] is True
    assert body["push_events"] is True
    assert body["merge_requests_events"] is True
    assert body["pipeline_events"] is True
    assert body["job_events"] is False


async def test_ensure_webhook_updates_existing_hook_to_enable_deployment_events():
    hook_url = "https://api.test/webhooks/gitlab"
    put_paths: list[str] = []
    put_bodies: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET" and req.url.path.endswith("/hooks"):
            return httpx.Response(200, json=[{"id": 42, "url": hook_url}])
        if req.method == "PUT" and req.url.path.endswith("/hooks/42"):
            put_paths.append(req.url.path)
            put_bodies.append(json.loads(req.content))
            return httpx.Response(200, json={"id": 42})
        raise AssertionError(f"unexpected request {req.method} {req.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        created = await GitlabClient("https://gl.test", "t").ensure_webhook(
            c, 9, hook_url, "new-secret", ["push", "merge_request", "pipeline", "deployment"]
        )
    assert created is False
    assert put_paths == ["/api/v4/projects/9/hooks/42"]
    assert put_bodies[0]["deployment_events"] is True
    assert put_bodies[0]["token"] == "new-secret"


async def test_ensure_webhook_keeps_deployment_events_false_when_not_requested():
    posted: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET" and req.url.path.endswith("/hooks"):
            return httpx.Response(200, json=[])
        if req.method == "POST" and req.url.path.endswith("/hooks"):
            posted.append(json.loads(req.content))
            return httpx.Response(201, json={"id": 1})
        raise AssertionError(f"unexpected request {req.method} {req.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        await GitlabClient("https://gl.test", "t").ensure_webhook(
            c, 9, "https://api.test/webhooks/gitlab", "secret", ["push", "merge_request", "pipeline"]
        )
    assert posted[0]["deployment_events"] is False


async def test_scan_projects_requests_deployment_events(db, seeded, monkeypatch):
    group = seeded["group"]
    group.auto_webhook = True
    group.webhook_secret = "whs-scan"
    await db.commit()

    calls: list[tuple] = []

    class FakeGitlab:
        async def list_admin_projects(self, client):
            return [
                {
                    "id": seeded["project"].gitlab_project_id,
                    "path": seeded["project"].path,
                    "path_with_namespace": seeded["project"].path,
                    "name": seeded["project"].name,
                    "default_branch": "master",
                }
            ]

        async def ensure_webhook(self, client, project_id, url, secret, events):
            calls.append((project_id, url, secret, events))
            return True

        async def list_webhooks(self, client, project_id):
            return []

    class FakeClientCtx:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(jobs_mod, "_gitlab", lambda g: FakeGitlab())
    monkeypatch.setattr(jobs_mod, "client_ctx", lambda: FakeClientCtx())

    result = await jobs_mod.scan_projects(db, group)

    assert result["webhooks_added"] == 1
    assert len(calls) == 1
    project_id, url, secret, events = calls[0]
    assert project_id == seeded["project"].gitlab_project_id
    assert url.endswith("/webhooks/gitlab")
    assert secret == "whs-scan"
    assert "deployment" in events
    assert set(events) == {"push", "merge_request", "pipeline", "deployment"}
