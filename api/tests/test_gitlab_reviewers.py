"""MR 创建：审核人写入 reviewer_ids（13.12 参数），assignee 仍为单指派人，描述保留 @ 展示行。"""

from __future__ import annotations

import json
import logging

import httpx

from vega.gitlab import GitlabClient

_USERS = {"alice": 101, "bob": 202, "carol": 303}


def _make_client(
    created: list[dict],
    *,
    reject_reviewers_status: int | None = None,
    existing_open: list[dict] | None = None,
):
    """MockTransport：/users 按 username 查 id；GET /merge_requests 返回已有 open MR；
    POST /merge_requests 记录请求 JSON。"""
    posts: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET" and req.url.path.endswith("/merge_requests"):
            assert req.url.params.get("state") == "opened"
            return httpx.Response(200, json=list(existing_open or []))
        if req.method == "GET" and req.url.path.endswith("/users"):
            username = req.url.params.get("username")
            uid = _USERS.get(username)
            return httpx.Response(200, json=[{"id": uid, "username": username}] if uid else [])
        if req.method == "POST" and req.url.path.endswith("/merge_requests"):
            body = json.loads(req.content)
            posts.append(body)
            if reject_reviewers_status is not None and "reviewer_ids" in body:
                return httpx.Response(
                    reject_reviewers_status, json={"message": "reviewer_ids is not supported"}
                )
            out = {"iid": 7, "web_url": "http://gl.test/team/repo/-/merge_requests/7", **body}
            created.append(out)
            return httpx.Response(201, json=out)
        raise AssertionError(f"unexpected request {req.method} {req.url}")

    return handler, posts


async def test_create_mr_writes_reviewer_ids_and_keeps_mention_line():
    created: list[dict] = []
    handler, posts = _make_client(created)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        mr = await GitlabClient("https://gl.test", "t").create_mr(
            c, 9,
            source="feature/x", target="main", title="T", description="正文",
            assignee_usernames=["alice", "bob", "alice"],
        )
    assert mr["iid"] == 7
    assert len(posts) == 1
    body = posts[0]
    assert body["reviewer_ids"] == [101, 202]  # 去重、保持顺序
    assert body["assignee_id"] == 101  # 第一个可解析用户
    assert "@alice" in body["description"] and "@bob" in body["description"]
    assert "审核人：@alice @bob @alice" in body["description"]


async def test_create_mr_skips_unknown_username(caplog):
    created: list[dict] = []
    handler, posts = _make_client(created)
    with caplog.at_level(logging.WARNING, logger="vega.gitlab"):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            await GitlabClient("https://gl.test", "t").create_mr(
                c, 9,
                source="feature/x", target="main", title="T", description="正文",
                assignee_usernames=["ghost", "bob"],
            )
    assert len(posts) == 1 and created  # MR 仍创建成功
    assert posts[0]["reviewer_ids"] == [202]
    assert posts[0]["assignee_id"] == 202
    assert any("ghost" in rec.getMessage() for rec in caplog.records)


async def test_create_mr_falls_back_when_reviewer_ids_rejected(caplog):
    for status in (400, 422):
        created: list[dict] = []
        handler, posts = _make_client(created, reject_reviewers_status=status)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="vega.gitlab"):
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
                mr = await GitlabClient("https://gl.test", "t").create_mr(
                    c, 9,
                    source="feature/x", target="main", title="T", description="正文",
                    assignee_usernames=["alice", "bob"],
                )
        assert mr["iid"] == 7 and created
        assert len(posts) == 2
        assert posts[0]["reviewer_ids"] == [101, 202]
        assert "reviewer_ids" not in posts[1]
        assert posts[1]["assignee_id"] == 101
        assert any("reviewer_ids" in rec.getMessage() and str(status) in rec.getMessage() for rec in caplog.records)


async def test_create_mr_caches_user_lookups():
    created: list[dict] = []
    lookups: list[str] = []
    handler, posts = _make_client(created)

    def spy(req: httpx.Request) -> httpx.Response:
        if req.method == "GET" and req.url.path.endswith("/users"):
            lookups.append(req.url.params["username"])
        return handler(req)

    async with httpx.AsyncClient(transport=httpx.MockTransport(spy)) as c:
        gl = GitlabClient("https://gl.test", "t")
        await gl.create_mr(
            c, 9, source="a", target="main", title="T", description="d",
            assignee_usernames=["alice"],
        )
        await gl.create_mr(
            c, 9, source="b", target="main", title="T", description="d",
            assignee_usernames=["alice"],
        )
    assert lookups == ["alice"]
    assert [p["reviewer_ids"] for p in posts] == [[101], [101]]

async def test_create_mr_reuses_existing_open_mr_without_post():
    created: list[dict] = []
    existing = {
        "iid": 42,
        "state": "opened",
        "source_branch": "feature/x",
        "web_url": "http://gl.test/team/repo/-/merge_requests/42",
    }
    handler, posts = _make_client(created, existing_open=[existing])
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        mr = await GitlabClient("https://gl.test", "t").create_mr(
            c, 9,
            source="feature/x", target="main", title="T", description="正文",
            assignee_usernames=["alice"],
        )
    assert mr["iid"] == 42
    assert posts == [] and created == []


async def test_create_mr_409_reuses_existing_mr():
    posts: list[dict] = []
    visible = {"mr": False}
    existing = {
        "iid": 55,
        "state": "opened",
        "source_branch": "feature/x",
        "web_url": "http://gl.test/team/repo/-/merge_requests/55",
    }

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET" and req.url.path.endswith("/merge_requests"):
            return httpx.Response(200, json=[existing] if visible["mr"] else [])
        if req.method == "POST" and req.url.path.endswith("/merge_requests"):
            posts.append(json.loads(req.content))
            visible["mr"] = True
            return httpx.Response(409, json={"message": "Another open merge request already exists"})
        raise AssertionError(f"unexpected request {req.method} {req.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        mr = await GitlabClient("https://gl.test", "t").create_mr(
            c, 9,
            source="feature/x", target="main", title="T", description="正文",
            assignee_usernames=[],
        )
    assert mr["iid"] == 55
    assert len(posts) == 1


async def test_create_mr_retries_network_timeout_5xx(monkeypatch):
    monkeypatch.setattr("vega.gitlab._POST_RETRY_DELAYS", (0.0, 0.0, 0.0))
    attempts: list[int] = []
    created: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET" and req.url.path.endswith("/merge_requests"):
            return httpx.Response(200, json=[])
        if req.method == "POST" and req.url.path.endswith("/merge_requests"):
            attempts.append(1)
            if len(attempts) == 1:
                raise httpx.ConnectError("connection refused")
            if len(attempts) == 2:
                raise httpx.ReadTimeout("timed out")
            if len(attempts) == 3:
                return httpx.Response(503, json={"message": "busy"})
            body = json.loads(req.content)
            out = {"iid": 7, "web_url": "http://gl.test/mr/7", **body}
            created.append(out)
            return httpx.Response(201, json=out)
        raise AssertionError(f"unexpected request {req.method} {req.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        mr = await GitlabClient("https://gl.test", "t").create_mr(
            c, 9,
            source="feature/x", target="main", title="T", description="正文",
            assignee_usernames=[],
        )
    assert mr["iid"] == 7 and len(created) == 1
    assert len(attempts) == 4


async def test_create_mr_timeout_then_409_reuses_server_created_mr(monkeypatch):
    monkeypatch.setattr("vega.gitlab._POST_RETRY_DELAYS", (0.0, 0.0, 0.0))
    attempts: list[int] = []
    visible = {"mr": False}
    existing = {
        "iid": 66,
        "state": "opened",
        "source_branch": "feature/x",
        "web_url": "http://gl.test/mr/66",
    }

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET" and req.url.path.endswith("/merge_requests"):
            return httpx.Response(200, json=[existing] if visible["mr"] else [])
        if req.method == "POST" and req.url.path.endswith("/merge_requests"):
            attempts.append(1)
            if len(attempts) == 1:
                # 服务端实际已建成功，只是响应超时丢失
                visible["mr"] = True
                raise httpx.ReadTimeout("timed out")
            return httpx.Response(409, json={"message": "conflict"})
        raise AssertionError(f"unexpected request {req.method} {req.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        mr = await GitlabClient("https://gl.test", "t").create_mr(
            c, 9,
            source="feature/x", target="main", title="T", description="正文",
            assignee_usernames=[],
        )
    assert mr["iid"] == 66
    assert len(attempts) == 2
