"""LLM 可选项：给前端自动压缩阈值控件展示模型登记的上下文窗口（只读）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from ..auth import current_person
from ..config import get_settings
from ..models import Person

router = APIRouter(prefix="/api/llm", tags=["llm"])


@router.get("/options")
async def llm_options(_me: Person = Depends(current_person)) -> dict:
    s = get_settings()
    return {
        "default_model": s.am_default_model,
        "default_context_window": s.claude_max_context_tokens,
        "context_windows": s.claude_model_context_windows,
    }
