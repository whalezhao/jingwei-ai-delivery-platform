"""个人设置 LLM 连接测试：/api/llm/test 的字段回落、模型策略、错误摘要与只读语义。"""

import json

import httpx
import respx

from conftest import login_as
from vega.config import get_settings
from vega.crypto import decrypt, encrypt


def _proxy_url() -> str:
    s = get_settings()
    return f"{s.am_base_url.rstrip('/')}/claude-code/{s.am_space_id}/v1/messages"


async def _login(client, db, username: str):
    token, person = await login_as(client, db, username, "pw")
    client.headers["Authorization"] = f"Bearer {token}"
    return person


async def test_llm_test_requires_auth(client):
    assert (await client.post("/api/llm/test", json={})).status_code == 401


async def test_llm_test_falls_back_to_saved_and_uses_form_override(client, db):
    p = await _login(client, db, "llm-saved")
    p.llm_base_url = "https://saved.llm/v1"
    p.llm_model = "saved/private-model"
    p.llm_api_key_enc = encrypt(get_settings().secret_key, "sk-saved")
    p.am_user_key_enc = encrypt(get_settings().secret_key, "sk-mem-saved")
    await db.commit()

    with respx.mock(assert_all_called=True) as rm:
        route = rm.post(_proxy_url()).mock(
            return_value=httpx.Response(200, json={"content": [{"type": "text", "text": "pong"}]})
        )

        # 表单留空：回落到已保存的 base_url / key，模型原样透传
        r = await client.post("/api/llm/test", json={})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["ok"] is True
        assert body["model"] == "saved/private-model"
        assert body["error"] is None
        assert isinstance(body["latency_ms"], int)
        req = route.calls.last.request
        assert req.headers["x-api-key"] == "sk-mem-saved"
        assert req.headers["p-url"] == "https://saved.llm/v1"
        assert req.headers["p-api-key"] == "sk-saved"
        sent = json.loads(req.content)
        assert sent["model"] == "saved/private-model"
        assert sent["max_tokens"] <= 16

        # 表单有值：优先用表单值，但不落库
        r = await client.post(
            "/api/llm/test",
            json={
                "llm_base_url": "https://draft.llm/v1",
                "llm_model": "draft-model",
                "llm_api_key": "sk-draft",
            },
        )
        assert r.status_code == 200, r.text
        assert r.json()["model"] == "draft-model"
        req = route.calls.last.request
        assert req.headers["p-url"] == "https://draft.llm/v1"
        assert req.headers["p-api-key"] == "sk-draft"
        assert json.loads(req.content)["model"] == "draft-model"

    await db.refresh(p)
    assert p.llm_base_url == "https://saved.llm/v1"
    assert p.llm_model == "saved/private-model"
    assert decrypt(get_settings().secret_key, p.llm_api_key_enc) == "sk-saved"


async def test_llm_test_rejects_unregistered_model_on_platform(client, db):
    await _login(client, db, "llm-platform")
    with respx.mock(assert_all_called=False) as rm:
        route = rm.post(_proxy_url()).mock(
            return_value=httpx.Response(200, json={"content": []})
        )
        r = await client.post("/api/llm/test", json={"llm_model": "workbuddy/unknown"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is False
    assert "workbuddy/unknown" in body["error"]
    assert body["latency_ms"] == 0
    assert not route.called


async def test_llm_test_rejects_bad_base_url(client, db):
    await _login(client, db, "llm-badurl")
    r = await client.post("/api/llm/test", json={"llm_base_url": "ftp://up.llm"})
    assert r.status_code == 200
    assert r.json()["ok"] is False
    assert "http://" in r.json()["error"]


async def test_llm_test_upstream_error_is_structured_and_never_echoes_key(client, db):
    await _login(client, db, "llm-upstream")
    dummy_key = "dummy-key-" + "value-123"
    with respx.mock() as rm:
        rm.post(_proxy_url()).mock(
            return_value=httpx.Response(
                401, json={"error": {"type": "authentication_error", "message": "invalid api key"}}
            )
        )
        r = await client.post(
            "/api/llm/test",
            json={"llm_base_url": "https://up.llm/v1", "llm_model": "m", "llm_api_key": dummy_key},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is False
    assert "HTTP 401" in body["error"]
    assert "invalid api key" in body["error"]
    assert dummy_key not in r.text


async def test_llm_test_network_failure_is_structured(client, db):
    await _login(client, db, "llm-net")
    with respx.mock() as rm:
        rm.post(_proxy_url()).mock(side_effect=httpx.ConnectError("connection refused"))
        r = await client.post(
            "/api/llm/test",
            json={"llm_base_url": "https://up.llm/v1", "llm_model": "m", "llm_api_key": "sk-x"},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is False
    assert "连不上 LLM 网关" in body["error"]


async def test_llm_test_undecryptable_saved_key(client, db):
    p = await _login(client, db, "llm-badenc")
    p.llm_base_url = "https://saved.llm/v1"
    p.llm_api_key_enc = "not-a-valid-token"
    await db.commit()
    r = await client.post("/api/llm/test", json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is False
    assert "无法解密" in body["error"]
