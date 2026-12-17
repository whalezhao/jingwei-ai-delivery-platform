"""LLM 解析链 + claude -p 的 agent-memory 环境组装。

解析规则（DESIGN §4.0）：
- plan 会话 / 开发任务：人员 → 研发组 → proxy 默认
- CICD 分析 / 组级分析：研发组 → proxy 默认
所有流量统一走 agent-memory proxy（anthropic Messages 协议），
p-url/p-api-key 由 proxy 决定上游协议与鉴权头，本系统不感知。
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from urllib.parse import quote

from .config import context_window_for, get_settings
from .crypto import decrypt
from .models import DevGroup, Person

log = logging.getLogger(__name__)


@dataclass
class LLMTarget:
    base_url: str | None = None
    api_key: str | None = None
    model: str | None = None
    effort: str | None = None  # 思考等级；空 = 不传 --effort，用模型默认
    source: str = "default"  # person / group / default
    # 自动压缩阈值（auto 或 token 数）；空 = 用全局 claude_auto_compact_tokens
    auto_compact: str | None = None


# claude --autocompact 只接受 auto 或 >=100000 的整数 tokens
AUTO_COMPACT_MIN = 100_000


def normalize_auto_compact(v: str | None) -> str | None:
    """规范化自动压缩阈值：空 = 继承（None）；auto；或 >=100000 的整数 tokens。"""
    text = (v or "").strip()
    if not text:
        return None
    if text.lower() == "auto":
        return "auto"
    if text.isdigit() and len(text) <= 15:  # llm_auto_compact VARCHAR(16) 上限
        n = int(text)
        if n >= AUTO_COMPACT_MIN:
            return str(n)
    raise ValueError(f"自动压缩阈值只能是 auto，或不小于 {AUTO_COMPACT_MIN} 的整数（tokens），收到 {v!r}")


def _person_llm(p: Person) -> LLMTarget | None:
    if p and p.llm_base_url:
        secret = get_settings().secret_key
        return LLMTarget(p.llm_base_url, decrypt(secret, p.llm_api_key_enc), p.llm_model, p.llm_effort, "person")
    return None


def _group_llm(g: DevGroup) -> LLMTarget | None:
    if g and g.llm_base_url:
        secret = get_settings().secret_key
        return LLMTarget(g.llm_base_url, decrypt(secret, g.llm_api_key_enc), g.llm_model, g.llm_effort, "group")
    return None


def resolve_llm(person: Person | None, group: DevGroup | None, *, person_first: bool = True) -> LLMTarget:
    """person_first=True：人员优先（plan 会话/开发任务）；False：只用组（CICD/组级分析）。"""
    target: LLMTarget | None = None
    if person_first and person:
        target = _person_llm(person)
    if not target and group:
        target = _group_llm(group)
    if not target:
        target = LLMTarget(source="default")
    # effort 与 model/url 独立按 人员 → 组 → 兜底 解析（人员可以只选思考等级不配 LLM）
    effort = (person.llm_effort if person_first and person else None) or (group.llm_effort if group else None)
    target.effort = effort or get_settings().am_default_effort
    # 自动压缩阈值同样独立解析：人员 → 组 → None（None 由 build_claude_env 落全局默认）
    target.auto_compact = (
        (person.llm_auto_compact if person_first and person else None)
        or (group.llm_auto_compact if group else None)
        or None
    )
    return target


def am_user_key(person: Person | None) -> str:
    """人员绑定的 agent-memory user_key 优先，否则平台公共 key。"""
    if person and person.am_user_key_enc:
        k = decrypt(get_settings().secret_key, person.am_user_key_enc)
        if k:
            return k
    return get_settings().am_user_key


def supported_model_names() -> list[str]:
    """部署认可的模型名：兜底模型 + 已登记上下文窗口的模型。

    窗口表不只是用量口径——proxy 只认它定价表里登记的名字，未登记的名字会让
    claude -p 整轮 api_error。两者都靠 .env 声明，这里合并成一份校验清单。
    """
    s = get_settings()
    return [s.am_default_model, *s.claude_model_context_windows]


def unsupported_model_message(model: str | None) -> str | None:
    """不在部署支持列表时返回可读错误（含模型名）；空值和已登记模型返回 None。"""
    if not model:
        return None
    known = supported_model_names()
    if model in known:
        return None
    return (
        f"模型 {model!r} 不在部署支持的模型列表中（可用: {', '.join(known)}）；"
        f"请改选已支持的模型、清空 llm_model 使用默认 {known[0]}，"
        f"或先在 VEGA_CLAUDE_MODEL_CONTEXT_WINDOWS 登记该模型；"
        f"配置自定义 base_url + api_key 后可用任意模型名"
    )


def resolve_model(model: str | None) -> str:
    """未登记的模型名回退默认，避免 claude -p 整轮 api_error。"""
    s = get_settings()
    if model and model != s.am_default_model and model not in s.claude_model_context_windows:
        log.warning("模型 %r 不在部署支持列表，回退默认 %r", model, s.am_default_model)
        return s.am_default_model
    return model or s.am_default_model


def model_for(target: LLMTarget) -> str:
    """自定义上游（base_url 有值）模型名原样透传；平台内建端点沿用回退规则。

    登记表只约束 proxy 自己定价/路由的名字；自定义上游的名字由用户负责，
    未登记仅告警，不能替换——否则用户配的模型会被悄悄换成平台默认。
    """
    if target.base_url:
        s = get_settings()
        model = target.model or s.am_default_model
        if target.model and target.model != s.am_default_model and target.model not in s.claude_model_context_windows:
            log.warning("自定义上游模型 %r 未在部署登记，按原样透传", target.model)
        return model
    return resolve_model(target.model)


def build_claude_env(
    target: LLMTarget,
    *,
    team_id: str | None,
    agent_id: str | None,
    user_key: str,
    conversation_id: str | None = None,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    """组装 claude -p 的 env：base_url 指向 proxy + 自定义绑定头。

    conversation_id：proxy 的全局会话按 x-conversation-id 记忆资产选择，同一 id 只在
    首次被问「是否关联团队资产」，之后直选注入——各业务传稳定 id（会话/任务/MR）。
    """
    s = get_settings()
    headers: list[str] = []
    # team/agent 必须成对下发：proxy 只有两者都在账号可见列表里命中才直选注册；
    # 只给 team 时它会发"选专家"表单，给错 agent 时它判 mismatch 回退"是否关联资产"
    # 表单——两种都是 AskUserQuestion，而 claude -p 里该工具被禁用，这一轮直接报错作废。
    # 宁可整组都不下发（会话照常跑，只是不注入团队资产），也不发半套。
    if team_id and agent_id:
        # HTTP 头值不允许非 ASCII（claude CLI 会拒掉整个 ANTHROPIC_CUSTOM_HEADERS 直接退出 1），
        # 中文 team/agent id 用百分号编码传输，ASCII id 原样
        headers.append(f"x-team-id: {quote(team_id)}")
        headers.append(f"x-agent-id: {quote(agent_id)}")
        # 没有 x-conversation-id 时 proxy 整段跳过 session-init，连表单都不会发，
        # 所以它跟 team/agent 同生同死
        if conversation_id:
            headers.append("x-task-id: no-task")
            headers.append(f"x-conversation-id: {quote(conversation_id)}")
    if target.base_url:
        headers.append(f"p-url: {target.base_url}")
        if target.api_key:
            headers.append(f"p-api-key: {target.api_key}")
    # proxy 把响应的 content-encoding 头剥掉却转发压缩后的 body（上游按客户端的
    # accept-encoding 压了）。claude 客户端自带 br/zstd，遇到会压缩的自定义上游
    # （如 DeepSeek）就解析失败：claude -p 退出 1，stderr 只有一句无关的
    # unrecognized_model 告警（"JSON Parse error: Unexpected token '('"）。
    # 显式要 identity，让上游不压缩。
    headers.append("accept-encoding: identity")

    # 兜底层：proxy 不认 claude 原生模型名，须显式指定其默认模型。
    # 平台端点未登记的模型名会回退默认；自定义上游的名字原样透传。
    model = model_for(target)
    env = {
        "ANTHROPIC_BASE_URL": f"{s.am_base_url.rstrip('/')}/claude-code/{s.am_space_id}",
        "ANTHROPIC_API_KEY": user_key,
        "ANTHROPIC_AUTH_TOKEN": user_key,
        "ANTHROPIC_CUSTOM_HEADERS": "\n".join(headers),
        # 避免 runner 机器上的全局 ~/.claude 配置串味
        "CLAUDE_CONFIG_DIR": os.environ.get("VEGA_CLAUDE_CONFIG_DIR", os.path.expanduser("~/.claude-vega")),
        "DISABLE_TELEMETRY": "1",
        # 输出单独限量：claude 默认 max_tokens 128000 会和输入抢上下文
        "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(s.claude_max_output_tokens),
        # 自定义模型名 claude CLI 不识别，不显式声明窗口会 -p 直接退出 1（unrecognized_model）
        "CLAUDE_CODE_MAX_CONTEXT_TOKENS": str(context_window_for(model)),
        # 思考等级随 claude_env 通道下发（解析链产物），run_claude 取走组装 --effort
        "VEGA_CLAUDE_EFFORT": target.effort or s.am_default_effort,
        # 自动压缩阈值同上；未配置时落全局默认（auto）
        "VEGA_CLAUDE_AUTOCOMPACT": target.auto_compact or str(s.claude_auto_compact_tokens),
    }
    log.info(
        "claude config: model=%s effort=%s autocompact=%s source=%s",
        model,
        env["VEGA_CLAUDE_EFFORT"] or "-",
        target.auto_compact or f"default:{s.claude_auto_compact_tokens}",
        target.source,
    )
    # claude 的后台调用（生成会话标题等）走 haiku/sonnet 映射，不一起改掉会 404 → claude -p 退出 1
    for k in ("ANTHROPIC_MODEL", "ANTHROPIC_SMALL_FAST_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL"):
        env[k] = model
    if extra:
        env.update(extra)
    return env
