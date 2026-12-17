"""agent-memory 下拉数据源：转发 hub meta RPC 的薄代理。"""

from types import SimpleNamespace

import httpx
import pytest

from vega.models import AppSetting
from vega.routers import am as am_router


@pytest.fixture
async def am_on(db):
    """集成中心开关默认关；下拉接口只在开启后才转发 RPC。"""
    db.add(AppSetting(key=am_router.AM_ENABLED_KEY, value="1"))
    await db.commit()
    yield
    row = await db.get(AppSetting, am_router.AM_ENABLED_KEY)
    if row:
        await db.delete(row)
        await db.commit()


async def test_am_teams_and_agents(client, admin_client, monkeypatch, am_on):
    # 未登录 401
    r = await client.get("/api/am/teams")
    assert r.status_code == 401

    calls = []

    async def fake_rpc(method, body, key, base):
        calls.append((method, body))
        if method == "team/list":
            return {
                "items": [
                    {"team_id": "team-a", "name": "团队A", "description": "d1"},
                    {"team_id": "team-b", "name": "团队B", "description": ""},
                ],
                "total": 2,
            }
        return {"items": [{"agent_id": "agt-1", "name": "专家1", "description": "x"}], "total": 1}

    monkeypatch.setattr(am_router, "_rpc", fake_rpc)
    r = await admin_client.get("/api/am/teams")
    assert r.status_code == 200
    assert r.json() == [
        {"id": "team-a", "name": "团队A", "description": "d1"},
        {"id": "team-b", "name": "团队B", "description": ""},
    ]

    # team_id 必填
    assert (await admin_client.get("/api/am/agents")).status_code == 422

    r = await admin_client.get("/api/am/agents", params={"team_id": "team-a"})
    assert r.status_code == 200
    assert r.json() == [{"id": "agt-1", "name": "专家1", "description": "x"}]
    assert calls[1][1]["team_id"] == "team-a"


async def test_am_rpc_error_maps_502(admin_client, monkeypatch, am_on):
    async def bad_rpc(method, body, key, base):
        from fastapi import HTTPException

        raise HTTPException(502, "agent-memory team/list 失败：upstream down")

    monkeypatch.setattr(am_router, "_rpc", bad_rpc)
    r = await admin_client.get("/api/am/teams")
    assert r.status_code == 502


class _FakeResp:
    def __init__(self, status: int, headers: dict, body: bytes = b""):
        self.status_code = status
        self.headers = httpx.Headers(headers)
        self._body = body
        self.closed = False

    async def aiter_bytes(self):
        yield self._body

    async def aclose(self):
        self.closed = True


def _fake_hub(monkeypatch, resp):
    """不走真实网络：替换 am 模块看到的 httpx.AsyncClient，返回固定上游响应。"""

    class _Client:
        def __init__(self, **_kw):
            self.closed = False

        def build_request(self, method, url, headers=None, content=None):
            return httpx.Request(method, url)

        async def send(self, req, stream=True):
            return resp

        async def aclose(self):
            self.closed = True

    monkeypatch.setattr(
        am_router, "httpx", SimpleNamespace(AsyncClient=_Client, HTTPError=httpx.HTTPError)
    )


async def test_panel_asset_spa_html_becomes_404(client, monkeypatch, am_on):
    # hub 对未知路径回退 SPA HTML：缺失的 /assets/ 资源不能透传 200 HTML
    resp = _FakeResp(200, {"content-type": "text/html; charset=utf-8"}, b"<html>spa</html>")
    _fake_hub(monkeypatch, resp)
    r = await client.get("/assets/index-oldhash.js")
    assert r.status_code == 404
    assert resp.closed


async def test_panel_asset_upstream_404_stays_404(client, monkeypatch, am_on):
    resp = _FakeResp(404, {"content-type": "text/plain"}, b"not found")
    _fake_hub(monkeypatch, resp)
    r = await client.get("/assets/index-oldhash.js")
    assert r.status_code == 404
    assert resp.closed


async def test_panel_asset_proxies_js(client, monkeypatch, am_on):
    resp = _FakeResp(200, {"content-type": "application/javascript"}, b"export default 1;")
    _fake_hub(monkeypatch, resp)
    r = await client.get("/assets/index-abc12345.js")
    assert r.status_code == 200
    assert r.text == "export default 1;"
    assert r.headers["content-type"].startswith("application/javascript")
