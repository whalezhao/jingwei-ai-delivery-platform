"""评审档 argv 与提示词：CRG MCP/LSP 优先、只读 Bash 白名单与轮次上限。"""

from __future__ import annotations

from vega.claude import egm_plan_args, egm_review_args, light_review_args
from vega.config import get_settings
from vega.runner import EGM_REVIEW_RULES, LIGHT_REVIEW_PROMPT

MCP_READ_TOOLS = [
    "mcp__code-review-graph__get_minimal_context_tool",
    "mcp__code-review-graph__semantic_search_nodes_tool",
    "mcp__code-review-graph__query_graph_tool",
    "mcp__code-review-graph__get_impact_radius_tool",
    "mcp__code-review-graph__list_graph_stats_tool",
]

READONLY_BASH = [
    "Bash(grep *)",
    "Bash(ls *)",
    "Bash(ls)",
    "Bash(cat *)",
    "Bash(head *)",
    "Bash(tail *)",
    "Bash(sed -n *)",
    "Bash(wc *)",
    "Bash(find *)",
    "Bash(diff *)",
    "Bash(stat *)",
    "Bash(file *)",
    "Bash(pwd)",
    "Bash(echo *)",
    "Bash(realpath *)",
    "Bash(git status *)",
    "Bash(git -C * diff *)",
    "Bash(git -C * log *)",
]

FORBIDDEN_BASH = [
    "Bash(curl *)",
    "Bash(rm *)",
    "Bash(cd *)",
    "Bash(tee *)",
    "Bash(sed -i *)",
]


def _tools(args: list[str]) -> list[str]:
    return args[args.index("--allowedTools") + 1].split(",")


def test_review_args_allow_crg_lsp_and_readonly_bash():
    for args in (
        egm_review_args("sid", "/tmp/art"),
        light_review_args("sid", "/tmp/art", extra_dirs=["/tmp/wt"]),
    ):
        tools = _tools(args)
        for tool in MCP_READ_TOOLS:
            assert tool in tools, tool
        assert "LSP" in tools
        for rule in READONLY_BASH:
            assert rule in tools, rule
        for rule in FORBIDDEN_BASH:
            assert rule not in tools, rule
        assert "Bash" not in tools
        assert "--dangerously-skip-permissions" not in args
        # 写权限仍只落产物目录
        assert any(t.startswith(("Write(", "Edit(")) and t.endswith("/art/**)") for t in tools)
        assert not any(t.startswith(("Write(", "Edit(")) and "/wt/**)" in t for t in tools)


def test_egm_plan_args_also_get_readonly_bash():
    tools = _tools(egm_plan_args("sid", False, "/tmp/art"))
    for rule in ("Bash(grep *)", "Bash(ls *)", "Bash(git log *)", "Bash(git -C * diff *)"):
        assert rule in tools, rule
    for rule in FORBIDDEN_BASH:
        assert rule not in tools, rule


def test_review_args_allow_am_curl_only():
    """评审两档放行 AM 注入的只读检索 curl，且地址跟随配置、不放行其他 host。"""
    settings = get_settings()
    am = settings.am_base_url.rstrip("/")
    kn = settings.am_knowledge_base_url.rstrip("/")
    expected = [
        f"Bash(curl *{am}/memory-bridge/*)",
        f"Bash(curl *{am}/skill-bridge/*)",
        f"Bash(curl *{kn}/v3/tools/*)",
    ]
    for args in (
        egm_review_args("sid", "/tmp/art"),
        light_review_args("sid", "/tmp/art", extra_dirs=["/tmp/wt"]),
    ):
        tools = _tools(args)
        for rule in expected:
            assert rule in tools, rule
        curls = [t for t in tools if "curl" in t]
        assert sorted(curls) == sorted(expected), curls
        assert "Bash" not in tools
        assert "Bash(curl *)" not in tools
        # 只放行配置的 AM/知识服务 host，不给任意 host
        for rule in curls:
            assert am in rule or kn in rule, rule
        assert not any(
            t.startswith("Bash(") and "curl" in t and "example.com" in t for t in tools
        )


def test_review_args_am_curl_follows_override():
    tools = _tools(egm_review_args("sid", "/tmp/art", am_url="http://am.internal:9000/"))
    assert "Bash(curl *http://am.internal:9000/memory-bridge/*)" in tools
    assert "Bash(curl *http://am.internal:9000/skill-bridge/*)" in tools
    assert "Bash(curl *)" not in tools
    tools = _tools(light_review_args("sid", "/tmp/art", am_url="http://am.internal:9000/"))
    assert "Bash(curl *http://am.internal:9000/memory-bridge/*)" in tools
    assert "Bash(curl *http://am.internal:9000/skill-bridge/*)" in tools
    assert "Bash(curl *)" not in tools


def test_light_review_max_turns_raised():
    args = light_review_args("sid", "/tmp/art")
    assert args[args.index("--max-turns") + 1] == "80"


def test_light_review_prompt_prefers_crg_lsp_and_restricts_bash():
    text = LIGHT_REVIEW_PROMPT.format(design="d.md", baseline="BASE", repo="/repo", art="/art")
    for kw in (
        "mcp__code-review-graph__get_minimal_context_tool",
        "mcp__code-review-graph__semantic_search_nodes_tool",
        "mcp__code-review-graph__query_graph_tool",
        "mcp__code-review-graph__get_impact_radius_tool",
        "repo_root=",
        "LSP",
        "只有 CRG/LSP 报错或明确不可用时",
        "降级",
        "说明降级原因与未覆盖范围",
        "只读 Bash",
        "禁止写/改代码",
        "禁止重定向写文件",
        "禁止 `cd ... && git ...`",
        "git -C",
        "~/.m2",
        "skill-bridge",
        "跨仓契约/接口不一致",
        "数据/表结构迁移或状态写入错误",
        "安全漏洞",
        "伪代码级细节",
        "空指针/边界条件/参数顺序/函数签名",
        "不得计入 blockers",
        "修订版方案（rework 版本）评审",
        "只把本轮修订新引入的同类契约级问题列为阻塞项",
    ):
        assert kw in text, kw


def test_egm_review_rules_prefer_crg_lsp_and_restrict_bash():
    text = EGM_REVIEW_RULES.format(target="t.md", repo="/repo", art="/art", baseline="BASE")
    for kw in (
        "code-review-graph",
        "mcp__code-review-graph__",
        "repo_root=",
        "LSP",
        "CRG/LSP 报错或明确不可用时才降级",
        "说明降级原因与未覆盖范围",
        "只读 Bash",
        "禁止写/改代码",
        "禁止重定向写文件",
        "禁止 `cd ... && git ...`",
        "git -C",
        "~/.m2",
        "skill-bridge",
        "覆盖 preset 的默认分级",
        "跨仓契约/接口不一致",
        "数据/表结构迁移或状态写入错误",
        "安全漏洞",
        "伪代码级细节",
        "不得计入阻塞项",
        "修订版方案（rework 版本）评审",
        "阻塞项（blocking）与建议（suggestions）",
    ):
        assert kw in text, kw
