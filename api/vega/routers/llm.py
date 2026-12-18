"""LLM 可选项与个人配置连通性测试。"""

from __future__ import annotations

import time

from fastapi import APIRouter, Depends

from ..auth import current_person
from ..config import get_settings
from ..crypto import decrypt
from ..llm import LLMTarget, model_for, unsupported_model_message
from ..llm_client import probe_llm
from ..models import Person
from ..schemas import LLMTestIn, LLMTestOut

router = APIRouter(prefix="/api/llm", tags=["llm"])


@router.get("/options")
async def llm_options(_me: Person = Depends(current_person)) -> dict:
    s = get_settings()
    return {
        "default_model": s.am_default_model,
        "default_context_window": s.claude_max_context_tokens,
        "context_windows": s.claude_model_context_windows,
    }


@router.post("/test", response_model=LLMTestOut)
async def test_llm(body: LLMTestIn, me: Person = Depends(current_person)) -> LLMTestOut:
    """用当前登录人的表单值试连 LLM（未填字段回落已保存配置）；不写库、不回显密钥。"""
    s = get_settings()
    base_url = body.llm_base_url or me.llm_base_url or ""
    model = body.llm_model or me.llm_model or None
    if base_url and not base_url.startswith(("http://", "https://")):
        return LLMTestOut(ok=False, latency_ms=0, error="LLM Base URL 必须以 http:// 或 https:// 开头")
    if not base_url:
        # 内置端点按登记表校验，不自动回退默认模型
        err = unsupported_model_message(model)
        if err:
            return LLMTestOut(ok=False, latency_ms=0, model=model, error=err)
    api_key = body.llm_api_key or ""
    if not api_key and me.llm_api_key_enc:
        try:
            api_key = decrypt(s.secret_key, me.llm_api_key_enc) or ""
        except Exception:  # noqa: BLE001
            return LLMTestOut(
                ok=False,
                latency_ms=0,
                model=model,
                error="已保存的 API Key 无法解密（VEGA_SECRET_KEY 是否变更过？）",
            )
    target = LLMTarget(base_url or None, api_key or None, model, None, "person")
    resolved = model_for(target)
    start = time.perf_counter()
    ok, error = await probe_llm(target, person=me)
    latency_ms = int((time.perf_counter() - start) * 1000)
    return LLMTestOut(ok=ok, latency_ms=latency_ms, model=resolved, error=error)
