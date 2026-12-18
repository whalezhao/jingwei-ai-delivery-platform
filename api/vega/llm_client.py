"""一次性 LLM 调用（CICD 分析、成员 AI 对配、组级分析）。

统一走 agent-memory proxy 的 anthropic Messages 协议：
p-url/p-api-key 由 proxy 负责协议转换与鉴权头，本模块不感知上游类型。
"""

from __future__ import annotations

import json

import httpx

from .config import get_settings
from .llm import LLMTarget, am_user_key, model_for
from .models import DevGroup, Person


class LLMError(RuntimeError):
    pass


async def ask_llm(
    prompt: str,
    *,
    system: str = "",
    target: LLMTarget,
    person: Person | None = None,
    group: DevGroup | None = None,
    max_tokens: int = 2048,
    timeout: float = 120.0,
) -> str:
    s = get_settings()
    headers: dict[str, str] = {
        "x-api-key": am_user_key(person),
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }
    if group and group.am_team_id:
        headers["x-team-id"] = group.am_team_id
    if target.base_url:
        headers["p-url"] = target.base_url
        if target.api_key:
            headers["p-api-key"] = target.api_key

    body: dict = {
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": prompt}],
    }
    if system:
        body["system"] = system
    # 与 claude -p 同一条规则：平台端点未登记回退默认，自定义上游原样透传
    body["model"] = model_for(target)

    url = f"{s.am_base_url.rstrip('/')}/claude-code/{s.am_space_id}/v1/messages"
    async with httpx.AsyncClient(timeout=timeout, verify=False) as client:
        r = await client.post(url, json=body, headers=headers)
    if r.status_code != 200:
        raise LLMError(f"LLM 调用失败 {r.status_code}: {r.text[:300]}")
    data = r.json()
    parts = [b.get("text", "") for b in data.get("content", []) if b.get("type") == "text"]
    if not parts:
        raise LLMError(f"LLM 返回无文本块: {str(data)[:300]}")
    return "".join(parts)


def _clip(text: str, limit: int = 300) -> str:
    return " ".join(text.split())[:limit]


def _upstream_error(r: httpx.Response) -> str:
    """把上游/网关的错误响应压成一句可读摘要（JSON 优先，兜底原文）。"""
    detail = ""
    try:
        data = r.json()
    except ValueError:
        detail = r.text
    else:
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict):
                detail = str(err.get("message") or err.get("type") or "")
            elif isinstance(err, str):
                detail = err
            if not detail:
                detail = json.dumps(data, ensure_ascii=False)
        else:
            detail = json.dumps(data, ensure_ascii=False)
    detail = _clip(detail)
    return f"上游返回 HTTP {r.status_code}" + (f"：{detail}" if detail else "")


async def probe_llm(
    target: LLMTarget,
    *,
    person: Person | None = None,
    timeout: float = 15.0,
) -> tuple[bool, str | None]:
    """发一条最小 Messages 请求验证连通性，返回 (ok, 错误摘要)；不抛网络/上游异常。

    与 ask_llm 走同一条 agent-memory proxy 通道、同一套模型策略；自定义上游
    p-url/p-api-key 原样透传，不落库。
    """
    s = get_settings()
    headers: dict[str, str] = {
        "x-api-key": am_user_key(person),
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }
    if target.base_url:
        headers["p-url"] = target.base_url
        if target.api_key:
            headers["p-api-key"] = target.api_key
    body = {
        "model": model_for(target),
        "max_tokens": 16,
        "messages": [{"role": "user", "content": "ping"}],
    }
    url = f"{s.am_base_url.rstrip('/')}/claude-code/{s.am_space_id}/v1/messages"
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=5.0), verify=False) as client:
            r = await client.post(url, json=body, headers=headers)
    except httpx.TimeoutException:
        return False, f"请求超时（{timeout:g}s）"
    except httpx.HTTPError as e:
        return False, f"连不上 LLM 网关：{e}"
    if r.status_code != 200:
        return False, _upstream_error(r)
    try:
        data = r.json()
    except ValueError:
        return False, f"返回非 JSON 响应：{_clip(r.text)}"
    if not isinstance(data, dict) or not isinstance(data.get("content"), list):
        return False, f"返回非预期响应：{_clip(json.dumps(data, ensure_ascii=False))}"
    return True, None
