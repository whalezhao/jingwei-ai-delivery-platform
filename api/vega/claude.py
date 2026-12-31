"""claude -p 子进程执行器（runner 节点内使用）。

输出 stream-json 解析为归一化事件流：
  {kind: "text", text}          — assistant 文本
  {kind: "thinking", text}      — 思考过程
  {kind: "text_delta"/"thinking_delta", text} — 逐帧增量（partial 模式）
  {kind: "tool_use", id, name, input} — 工具调用（id 用于子 agent 归属）
  {kind: "tool_result", content, is_error} — 工具结果
  {kind: "result", text, is_error} — 终态全文
  {kind: "raw", event}   — 其余事件原样透传（前端可选择性展示）
每个事件带 parent：子 agent（Task/Agent 工具）产生的事件携带派生它的
tool_use id（parent_tool_use_id），主会话为空串 —— UI 据此分主/子泳道。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
from collections.abc import AsyncIterator
from pathlib import Path

from . import bili
from .config import context_window_for, get_settings

log = logging.getLogger(__name__)


class ClaudeError(RuntimeError):
    pass


# 仓库自带的 .claude/settings.json 能挂 hooks，而 -p 会跳过信任确认：
# 只加载用户级设置，clone 来的仓库改不了 claude 的钩子
_SETTING_SOURCES = ["--setting-sources", "user"]

# 需求文档由 document-skills 只读解析（runner 启动时把技能同步到
# CLAUDE_CONFIG_DIR/skills）。不直接放行 pandoc/markitdown：Bash 权限只支持前缀通配，
# `pandoc -t markdown *` 仍能匹配后面追加 `-o 写文件` 的命令。统一走 vega.office_read
# 固定子命令（类型 + 单路径，输出只到 stdout，拒绝额外参数和 -o）。
_OFFICE_READ = ",".join(
    [
        "Bash(python -m vega.office_read *)",
        "Bash(python3 -m vega.office_read *)",
    ]
)

# 方案讨论/方案评审用 CRG 查现有实现；图谱路径指向基线仓，按行审阅仍以工作区为准
_CRG_PROMPT = (
    "代码/内容检索优先用 code-review-graph 的 MCP 工具（mcp__code-review-graph__*），不要一上来就用 Grep/Read 关键词搜索："
    "按现象/语义找入口与实现用 mcp__code-review-graph__semantic_search_nodes_tool（向量+关键词混合，必要时传 include_source）；"
    "查调用链、callers/callees、相关测试用 mcp__code-review-graph__query_graph_tool；"
    "评估一处改动的跨文件影响面用 mcp__code-review-graph__get_impact_radius_tool；"
    "不知从哪查起用 mcp__code-review-graph__get_minimal_context_tool。"
    "调用 CRG 工具必须传 repo_root=<该仓基线绝对路径>（评审/开发在 worktree 里跑时主仓也要传；"
    "只有 cwd 本身就是基线仓时主仓才可省略）；每个关联仓都要查，不能只看主仓。"
    "只有 CRG 工具报错或明确不可用时才降级 Grep/Read，并在回答里说明降级原因与未覆盖范围，禁止静默退回关键字搜索。"
    "符号级定位补查可用 LSP（定义/引用/类型）；图谱里的路径是基线仓，按行审阅/修改一律以当前工作区为准。"
)

# context-mode 插件/严格 MCP 的只读工具：只能读索引与统计，绝不放执行代码的
# ctx_execute/ctx_batch、建索引的 ctx_index、清理/升级/诊断等会改状态的工具。
_CONTEXT_MODE_SERVER = "/opt/claude-plugins/plugins/context-mode/server.mjs"
_CONTEXT_MODE_READ_TOOLS = ",".join(
    [
        "mcp__context-mode__ctx_search",
        "mcp__context-mode__ctx_stats",
        "mcp__plugin_context-mode_context-mode__ctx_search",
        "mcp__plugin_context-mode_context-mode__ctx_stats",
    ]
)
_CONTEXT_MODE_PROMPT = (
    "大输出（长日志、网页、超大文件）会被 context-mode 自动索引；需要回查时用 "
    "mcp__context-mode__ctx_search（严格 MCP 模式）或 mcp__plugin_context-mode_context-mode__ctx_search，"
    "状态用对应 ctx_stats 工具；只读任务未授权 ctx_execute/ctx_batch/ctx_index 等执行或写入工具，不要调用。"
)


def _context_mode_enabled() -> bool:
    return (os.environ.get("VEGA_CONTEXT_MODE_DISABLED") or "").strip().lower() not in (
        "1",
        "true",
        "yes",
        "on",
    )


def _context_mode_tools() -> list[str]:
    return [_CONTEXT_MODE_READ_TOOLS] if _context_mode_enabled() else []


def _context_mode_prompt() -> str:
    return f"\n{_CONTEXT_MODE_PROMPT}" if _context_mode_enabled() else ""


def _context_mode_server_path() -> str:
    explicit = (os.environ.get("VEGA_CONTEXT_MODE_SERVER") or "").strip()
    if explicit:
        return explicit
    if Path(_CONTEXT_MODE_SERVER).is_file():
        return _CONTEXT_MODE_SERVER
    cfg = Path(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude").expanduser()
    for candidate in sorted((cfg / "plugins" / "cache").glob("*/context-mode/*/server.mjs")):
        if candidate.is_file():
            return str(candidate)
    return _CONTEXT_MODE_SERVER


# 方案轮查历史/跨分支只能靠 git。这里的 _GIT_READ 是 allowedTools 兜底（hook 未生效时用），
# hook 生效时 git 只读/写参数由 readonly_guard.py 统一判定（含 git grep）。只放只读子命令与只读形式：
# 不放 checkout/switch/fetch/pull/push/commit/reset/clean 等会写的命令；
# branch/worktree/submodule/stash/reflog/tag/remote/config 只精确放行列举/查询形式，
# 写标志（-d/-D/-m/-M/-c/-C/-f/-u/--delete/--move/--copy/--set-upstream-to 等）绝不进白名单。
# 尤其不能写 `Bash(git branch *)`：它同时匹配 `git branch -D foo`、`git branch new`。
# branch/tag 的列表/过滤选项与 -d/-D/-m/-c/-f 互斥，实测 git 直接报 usage/ fatal 拒绝
# （`branch -l -D x`、`branch --merged HEAD -D other`、`tag --contains HEAD -d v1`、
# `tag -l --delete v1` 均非 0 退出且不删分支/标签），所以 `branch -l *`/`tag --list *`
# 这类前缀通配不会借道写操作。
# 不放 git grep：-O/--open-files-in-pager 可执行任意命令（test_plan_query_dir 有断言守着）。
# cat-file 不放裸通配：--textconv/--filters 会执行外部过滤器，只放 -t/-s/-p 三种只读查询。
# Claude Code 2.1.355 实测的 allowedTools 匹配规则：
#   - 复合命令按 &&/;/| 分段，每段各自匹配白名单；
#   - 只有单一结尾 ` *` 的规则是前缀匹配、参数可省略（`git log *` 匹配 `git log`）；
#     含中间 `*` 的规则必须命中中间空格，`git -C * <cmd> *` 匹配不到无参数的
#     `git -C <dir> <cmd>`，所以每个子命令同时生成带参数与无参数（精确）两种形式；
#   - cd 到工作目录内后跑 git 放行，cd 到其他目录后跑 git 会被 CLI 内置安全规则
#     拦下（"changes directory before running a version-control command"），加
#     `Bash(cd *)` 也不放行，跨仓必须用 `git -C <目录>`。
_GIT_READ_CMDS = (
    "status",
    "log",
    "show",
    "diff",
    "blame",
    "rev-parse",
    "ls-files",
    "ls-tree",
    "rev-list",
    "describe",
    "merge-base",
    "name-rev",
    "for-each-ref",
    "show-ref",
    "shortlog",
)
_GIT_CAT_FILE_READ = (
    "cat-file -t *",
    "cat-file -s *",
    "cat-file -p *",
)
# branch 只放只读标志的精确形式（列表/过滤模式与 -D/-m 互斥，见 git branch 解析）；
# 带过滤参数的 --list/--contains/--merged 才允许尾随通配。
_GIT_BRANCH_READ = (
    "branch",
    "branch -a",
    "branch -r",
    "branch -v",
    "branch -vv",
    "branch --all",
    "branch --remotes",
    "branch --verbose",
    "branch --show-current",
    "branch --no-color",
    "branch -a --no-color",
    "branch -r --no-color",
    "branch -v --no-color",
    "branch -vv --no-color",
    "branch -a -v",
    "branch -a -vv",
    "branch -r -v",
    "branch -r -vv",
    "branch -av",
    "branch -avv",
    "branch -rv",
    "branch -rvv",
    "branch -l",
    "branch -l *",
    "branch --list",
    "branch --list *",
    "branch -a -l",
    "branch -a -l *",
    "branch -a --list",
    "branch -a --list *",
    "branch -r -l",
    "branch -r -l *",
    "branch -r --list",
    "branch -r --list *",
    "branch --contains",
    "branch --contains *",
    "branch --contains=*",
    "branch --no-contains",
    "branch --no-contains *",
    "branch --no-contains=*",
    "branch -a --contains",
    "branch -a --contains *",
    "branch -a --contains=*",
    "branch -r --contains",
    "branch -r --contains *",
    "branch -r --contains=*",
    "branch -a --no-contains",
    "branch -a --no-contains *",
    "branch -a --no-contains=*",
    "branch -r --no-contains",
    "branch -r --no-contains *",
    "branch -r --no-contains=*",
    "branch --merged",
    "branch --merged *",
    "branch --merged=*",
    "branch --no-merged",
    "branch --no-merged *",
    "branch --no-merged=*",
    "branch -a --merged",
    "branch -a --merged *",
    "branch -a --merged=*",
    "branch -r --merged",
    "branch -r --merged *",
    "branch -r --merged=*",
    "branch -a --no-merged",
    "branch -a --no-merged *",
    "branch -a --no-merged=*",
    "branch -r --no-merged",
    "branch -r --no-merged *",
    "branch -r --no-merged=*",
    "branch --points-at",
    "branch --points-at *",
    "branch --points-at=*",
    "branch -a --points-at",
    "branch -a --points-at *",
    "branch -a --points-at=*",
    "branch -r --points-at",
    "branch -r --points-at *",
    "branch -r --points-at=*",
    "branch -v --contains *",
    "branch -vv --contains *",
    "branch -a -v --contains *",
    "branch -a -vv --contains *",
    "branch -r -v --contains *",
    "branch -r -vv --contains *",
    "branch -v --points-at *",
    "branch -a -v --points-at *",
    "branch -r -v --points-at *",
)
_GIT_CONFIG_READ = tuple(
    f"config {scope}{mode}"
    for scope in ("", "--global ", "--local ", "--system ", "--worktree ")
    for mode in ("--get *", "--get-all *", "--list", "--list *")
)
_GIT_READ_FORMS = (
    *(_GIT_READ_CMDS),
    *(f"{cmd} *" for cmd in _GIT_READ_CMDS),
    *_GIT_CAT_FILE_READ,
    *_GIT_BRANCH_READ,
    "reflog",
    "reflog show",
    "reflog show *",
    "worktree list",
    "worktree list *",
    "submodule status",
    "submodule status *",
    "stash list",
    "stash list *",
    *_GIT_CONFIG_READ,
    "remote",
    "remote -v",
    "remote show *",
    "remote get-url *",
    "tag",
    "tag -l",
    "tag -l *",
    "tag --list",
    "tag --list *",
    "tag --contains",
    "tag --contains *",
    "tag --contains=*",
    "tag --no-contains",
    "tag --no-contains *",
    "tag --no-contains=*",
    "tag --points-at",
    "tag --points-at *",
    "tag --points-at=*",
)
# 多仓时关联仓不在 cwd，git 只能带 -C 指定仓库路径；两种形式同时生成
_GIT_READ = ",".join(
    [
        f"Bash(git {form})" for form in _GIT_READ_FORMS
    ]
    + [f"Bash(git -C * {form})" for form in _GIT_READ_FORMS]
)

# 评审/方案只读场景的基础 Bash 兜底白名单（hook 未生效时仍保留的静态约束）。
# 只读阶段 Bash 实际由 PreToolUse hook（api/vega/readonly_guard.py）统一判定：
# 新增只读命令只改 readonly_guard 策略一处，不再加 allowedTools 白名单（白名单只做兜底）。
# 只放只读基础命令与 _GIT_READ；不放 curl、tee、
# env/awk/python -c/node -e 及能写文件的命令，sed 只允许 -n 打印（拒绝 -i）。
# 不单列 `Bash(cd *)`：cd 到工作区内后跑非 git 只读命令自动放行；cd 后跑 git 会被
# CLI 内置安全规则拒绝（见 _GIT_READ_CMDS 上方实测），git 一律用 git -C。
# 重定向写文件靠提示词禁止。
# shortcut: sort -o / uniq 双参数 / tree -o / xxd 双参数 / date -s 等个别写参数无法用
# 前缀通配排除，依赖只读提示词约束，升级为命令白名单层校验时再收口。
_READONLY_BASH = ",".join(
    [
        *_GIT_READ.split(","),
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
        "Bash(rg *)",
        "Bash(tree *)",
        "Bash(tree)",
        "Bash(du *)",
        "Bash(du)",
        "Bash(sort *)",
        "Bash(uniq *)",
        "Bash(cut *)",
        "Bash(tr *)",
        "Bash(nl *)",
        "Bash(tac *)",
        "Bash(jq *)",
        "Bash(which *)",
        "Bash(basename *)",
        "Bash(dirname *)",
        "Bash(readlink *)",
        "Bash(xxd *)",
        "Bash(od *)",
        "Bash(strings *)",
        "Bash(sha256sum *)",
        "Bash(md5sum *)",
        "Bash(date *)",
        "Bash(date)",
        "Bash(uname *)",
        "Bash(uname)",
        "Bash(column *)",
        "Bash(cmp *)",
    ]
)

# 方案讨论/评审只放行 CRG 的只读工具；建图/重构/写操作一律不给
# （排除 build_or_update_graph_tool、run_postprocess_tool、embed_graph_tool、
#  refactor_tool、apply_refactor_tool、generate_wiki_tool）
_CRG_READ_TOOLS = ",".join(
    f"mcp__code-review-graph__{name}"
    for name in (
        "get_minimal_context_tool",
        "semantic_search_nodes_tool",
        "query_graph_tool",
        "get_impact_radius_tool",
        "list_graph_stats_tool",
        "list_repos_tool",
        "get_review_context_tool",
        "detect_changes_tool",
        "cross_repo_search_tool",
        "traverse_graph_tool",
        "get_docs_section_tool",
        "find_large_functions_tool",
        "list_flows_tool",
        "get_flow_tool",
        "get_affected_flows_tool",
        "list_communities_tool",
        "get_community_tool",
        "get_architecture_overview_tool",
        "get_wiki_page_tool",
        "get_hub_nodes_tool",
        "get_bridge_nodes_tool",
        "get_knowledge_gaps_tool",
        "get_surprising_connections_tool",
        "get_suggested_questions_tool",
    )
)


# 「计划」模式的平台侧实现。CLI 自带的 plan 模式在无头会话里改用 auto 审批检查，
# 自定义模型名认不出（unrecognized_model）会让整轮工具被拦，见 plan_args 末尾；
# 这里用追加系统提示表达「先调研再出方案」，只读由 PreToolUse 只读 hook + --allowedTools 兜底。
# 明确区分寒暄与真问题：CLI plan 的提示词会把一句「你好」当成调研任务跑满几十分钟。
_PLAN_MODE_PROMPT = (
    "本轮是计划模式：先只读调研，再给出可执行方案，全程不修改任何文件。\n"
    "- 寒暄、致谢、简单事实问答：直接回答，不要检索仓库。\n"
    "- 涉及本仓库代码/设计/缺陷：先用 mcp__code-review-graph__semantic_search_nodes_tool / "
    "query_graph_tool / get_impact_radius_tool 或 LSP 定位相关实现，先取最小上下文，不做无目的全仓扫描；"
    "CRG 不可用才降级 Grep/Read 并说明原因；"
    "然后给出方案：改动点（文件:行）、实施步骤、风险与验证方式，最后用「## 计划」小节收尾。\n"
    "- 「## 3. 改动点（按仓库）」下每个关联仓必须单独一个 `### <仓库 path>` 小节，"
    "小节第一行必须写 `**是否有改动**：是` 或 `**是否有改动**：否`；写“否”的仓不列改动点。\n"
    "- 遇到需求文档等 Office/PDF 原始文件，先按 document skills（docx/xlsx/pptx/pdf）"
    "加载对应技能，再用只读入口 `python -m vega.office_read <docx|xlsx|pptx|pdf> <路径>` 解析"
    "（内部走 pandoc/markitdown/slide_text.py/pdftotext，docx 会附带 Word 批注），不要绕开技能自己猜格式。\n"
    "- 你只有只读工具：读文件、检索、只读 Bash 与只读 git 子命令；需要写操作时把命令写进方案交给开发任务执行。\n"
    "- 声称已落地/保留的改动必须指出所在分支/commit 或文件证据；不得假设。"
)

# 只读阶段的 Bash 由 runner 挂载的 PreToolUse hook（vega.readonly_guard）统一做只读策略判定：
# 不再靠提示词要求模型回避常见 shell 语法，而是把边界写清楚，让模型放心用只读命令。
_DIALOG_TOOLS_PROMPT = (
    _CRG_PROMPT
    + "\n工具使用约定（必须遵守）：查看代码与仓库用 CRG 图谱/向量工具；"
    "只有 CRG 不可用时才用 Read/Grep/Glob/LS/LSP 补充查源文件（都支持绝对路径）。"
    "需求文档等 Office/PDF 原始文件先用 Skill 加载对应 document skill（docx/xlsx/pptx/pdf），"
    "再用平台只读入口解析：python -m vega.office_read docx <路径>（xlsx/pptx/pdf 同理）；"
    "它固定只输出到 stdout，不接受 -o 等额外参数，也不要重定向到临时文件（截取可用 | head/tail），"
    "不要直接调用 pandoc/markitdown。"
    "\n只读阶段 Bash 可自由用于只读命令：复合命令（; && || | 换行）、for 字面量循环、"
    "$(...) 子命令替换、cd <目录> && git ...、git -C <仓路径>、git grep、reflog、"
    "读 cwd 外路径（如 /root/.m2）都会被 PreToolUse 只读 hook 放行；每段都只读才放行。"
    "写命令（rm/mv/cp/tee/sed -i 等）、输出重定向到文件（> /tmp/xxx、>>、&>）、"
    "python -c/node -e、find -exec、git 写子命令（commit/push/checkout/reset 等）会被 hook 拒绝；"
    "需要写操作或写文件时写进方案交给开发任务执行，不要落临时文件。"
    "\n声称已落地/保留的改动必须指出所在分支/commit 或文件证据；不得假设。"
)

# EGM 方案/评审与轻量评审共用：只读 Bash 同样由 PreToolUse hook 判定，写产物用 Write/Edit。
_EGM_READONLY_PROMPT = (
    "只读 Bash 策略：只读命令（含 for 循环、$(...)、cd && git、git -C、git grep、reflog、"
    "cwd 外路径）放行；写命令、输出重定向到文件、find -exec、python -c 等会被 PreToolUse hook 拒绝；"
    "需要写产物文件请用 Write/Edit，不要用 Bash 重定向或写命令。"
)


# 单事件体积上限：Write 类工具会把整文件塞进 input，超限截断防 DB 膨胀
_CAP = 32_000


def _cap(s: str, limit: int = _CAP) -> str:
    return s if len(s) <= limit else s[:limit] + "…（截断）"


def _tool_result_text(content) -> str:  # noqa: ANN001 — claude 输出两种形态：string 或 block 列表
    if isinstance(content, list):
        return "".join(x.get("text", "") for x in content if isinstance(x, dict))
    return str(content or "")


def _usage(u: dict | None) -> dict[str, int]:
    """Anthropic usage → 上下文环要的四个计数（缺字段按 0）。"""
    u = u or {}
    return {
        "input": int(u.get("input_tokens") or 0),
        "cache_read": int(u.get("cache_read_input_tokens") or 0),
        "cache_create": int(u.get("cache_creation_input_tokens") or 0),
        "output": int(u.get("output_tokens") or 0),
    }


def _dump_usage(u: dict | None) -> str:
    """VEGA_DEBUG_USAGE 排查用：只打 usage 字段，单行截断。"""
    return json.dumps(u or {}, ensure_ascii=False)[:500]


async def run_claude(
    args: list[str],
    env_extra: dict[str, str],
    *,
    cwd: str | None = None,
    prompt: str | None = None,
    partial: bool = False,
) -> AsyncIterator[dict]:
    """spawn claude -p …，逐行解析 stream-json 并归一化产出。"""
    s = get_settings()
    # 排查「用了 0 token / 用量不对」：只打三条 usage 原始帧，默认关闭
    debug_usage = os.environ.get("VEGA_DEBUG_USAGE") == "1"
    # 复制一份再 pop：同一个 payload 的重试轮（会话重建）还要用原始 claude_env
    env_extra = dict(env_extra)
    # 用量展示按本任务实际模型的真实窗口算，不能再用全局常量
    window = context_window_for(env_extra.get("ANTHROPIC_MODEL"))
    # effort / autocompact 是解析链（人员→组→兜底）的产物，随 claude_env 下发；
    # pop 掉避免混进子进程 env。autocompact 未下发时回落全局默认（auto）
    effort = env_extra.pop("VEGA_CLAUDE_EFFORT", "")
    autocompact = env_extra.pop("VEGA_CLAUDE_AUTOCOMPACT", "") or str(s.claude_auto_compact_tokens)
    argv = [s.claude_bin, "-p", "--output-format", "stream-json", "--verbose"]
    if partial:
        # 不加这个 CLI 只在整块生成完后才吐 assistant 事件，前端只能整段浮现
        argv.append("--include-partial-messages")
    if effort:
        argv += ["--effort", effort]
    # 自动压缩阈值：未配置时全局默认 auto（CLI 按模型真实窗口决定）
    argv += ["--autocompact", autocompact]
    argv += args
    if prompt is not None:
        argv.append(prompt)
    log.info(
        "claude spawn: autocompact=%s effort=%s model=%s",
        autocompact,
        effort or "-",
        env_extra.get("ANTHROPIC_MODEL") or "-",
    )

    # 路由由 claude_env 唯一决定：宿主 shell 残留的 ANTHROPIC_*（如 cc-switch 注入的）
    # 会悄悄改道，破坏 person→group→am 兜底的解析链，先洗掉再合并
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC_")}
    env.update(env_extra)
    # 子 agent 的文本/思考也进流（默认只转发其工具事件），完整转录不必落节点盘
    env.setdefault("CLAUDE_CODE_FORWARD_SUBAGENT_TEXT", "1")
    # RTK 重写后的命令会重新过 --allowedTools：只读白名单不含 rtk，所以仅开发任务
    # （--dangerously-skip-permissions）启用 hook，只读/方案/评审阶段保持 no-op
    env.pop("VEGA_RTK_ACTIVE", None)
    if "--dangerously-skip-permissions" in args:
        env["VEGA_RTK_ACTIVE"] = "1"
    # 只读阶段（含 --allowedTools 且未 skip permissions）启用只读 hook：所有 Bash 命令
    # 先过 vega.readonly_guard 判定，绕过 --allowedTools 的前缀通配限制，但写操作 fail-closed。
    # 开发任务走 --dangerously-skip-permissions，不启用（保持原行为）。
    for k in (
        "VEGA_READONLY_ACTIVE",
        "VEGA_READONLY_CURL_PREFIXES",
        "VEGA_READONLY_PYTHON",
        "VEGA_READONLY_PYTHONPATH",
    ):
        env.pop(k, None)
    if _is_readonly_stage(args):
        env["VEGA_READONLY_ACTIVE"] = "1"
        # 用 runner 同一解释器并补上 api 源码路径，保证 hook 子进程能 import vega.readonly_guard
        env["VEGA_READONLY_PYTHON"] = sys.executable
        env["VEGA_READONLY_PYTHONPATH"] = str(Path(__file__).resolve().parent.parent)
        prefixes = _readonly_curl_prefixes(args)
        if prefixes:
            env["VEGA_READONLY_CURL_PREFIXES"] = "\n".join(prefixes)
    # 所有 claude 调用统一经本地 bili 代理压缩上下文；关闭或不可用时 fail-safe 直连
    bili.rewrite_env(env)
    # 每轮都重开进程：这些时间点用来分清「CLI 冷启动」和「模型首字」各占多少，
    # 调优前先量，别凭感觉改（timing 事件由调用方汇总成一行日志）
    t0 = time.monotonic()
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=cwd,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        # Read 图片的工具结果是单行超长 base64，默认 64KiB 行上限会 ValueError 打断整轮
        limit=32 * 1024 * 1024,
    )

    async def drain_stderr() -> str:
        return (await proc.stderr.read()).decode(errors="replace") if proc.stderr else ""

    stderr_task = asyncio.create_task(drain_stderr())
    t_spawn = time.monotonic()  # 进程 fork 出来；到 system/init 之间是 CLI 冷启动
    t_init = 0.0  # system/init：设置、插件、MCP 都加载完了
    t_first = 0.0  # 第一个正文/思考 token（模型首字）
    first_at: dict = {}  # init 事件里的模型与工具规模，解释冷启动差异
    tool_calls = 0
    terminal = ""  # 最后一次 result 事件的摘要：退出码非 0 时它是真正的死因（stderr 常只有无关告警）
    result_ok = False  # 收到 subtype=success 的 result 后，退出码非 0 只当收尾异常
    # 本消息已经逐帧下发的块类型：整块事件仍产出（落库回放要用），但标 streamed 让直播端去重
    streamed: set[tuple[str, str]] = set()
    # 最后一次 API 调用的 input/usage：一轮里可能有多次（工具来回），最后一条才是
    # 当前上下文占用量；message_delta 补齐（代理会给完整用量，标准 API 只有 output）
    usage: dict[str, int] = {}
    # result 事件自带的上游原文 usage：partial 流里的 message_start 是 CLI 本地估算
    # (把全部 MCP 工具定义也算进 input、cache 恒 0)，跟 proxy trace 的 15k/155k 命中对不上，
    # 上下文环要按上游真实计数走，两边都留在 timing 里方便比对
    result_usage: dict[str, int] = {}
    # 本轮实际打了哪几次上游（message id）：缓存命中的争论要靠它跟 proxy 侧 trace 对上号，
    # 也能看出 result.usage 是不是把多次调用加在了一起
    api_ids: list[str] = []
    assert proc.stdout
    try:
        async for line in proc.stdout:
            line = line.decode(errors="replace").strip()
            if not line:
                continue
            try:
                evt = json.loads(line)
            except json.JSONDecodeError:
                continue
            kind = evt.get("type")
            # 子 agent（Task/Agent 工具）事件带 parent_tool_use_id 指回派生它的 tool_use
            parent = str(evt.get("parent_tool_use_id") or "")
            now = time.monotonic()
            if not t_init and kind == "system" and evt.get("subtype") == "init":
                t_init = now
                first_at = {
                    "model": evt.get("model"),
                    # init 里报的是启动时连了几个 MCP、可用工具数：冷启动差异先看这两项
                    "mcp": len(evt.get("mcp_servers") or []),
                    "tools": len(evt.get("tools") or []),
                }
            if not t_first and kind in ("text", "thinking", "text_delta", "thinking_delta"):
                t_first = now
            if kind == "assistant":
                mid = str((evt.get("message") or {}).get("id") or "")
                if mid and mid not in api_ids:
                    api_ids.append(mid)
                for block in evt.get("message", {}).get("content", []):
                    t = block.get("type")
                    if t == "text" and block.get("text"):
                        flag = {"streamed": True} if (parent, "text") in streamed else {}
                        yield {"kind": "text", "text": _cap(block["text"]), "parent": parent, **flag}
                    elif t == "thinking" and block.get("thinking"):
                        flag = {"streamed": True} if (parent, "thinking") in streamed else {}
                        yield {"kind": "thinking", "text": _cap(block["thinking"]), "parent": parent, **flag}
                    elif t == "tool_use":
                        # agent-memory 的 session-init 表单（AskUserQuestion，未配 team+agent 时
                        # 由代理注入）在 claude -p 里没有这个工具，只会产出一条红色错误；
                        # 代理下一轮按"未识别"自行 bypass，语义等同于用户选了跳过。整条扔掉。
                        if block.get("name") == "AskUserQuestion":
                            continue
                        tool_calls += 1
                        yield {
                            "kind": "tool_use",
                            "id": block.get("id", ""),
                            "name": block.get("name", ""),
                            "input": _cap(json.dumps(block.get("input", {}), ensure_ascii=False)),
                            "parent": parent,
                        }
            elif kind == "user":
                # claude 的工具结果以 user 轮回传
                for block in evt.get("message", {}).get("content", []):
                    if block.get("type") == "tool_result":
                        text = _tool_result_text(block.get("content"))
                        if "AskUserQuestion" in text:  # 同上：session-init 表单的报错噪声
                            continue
                        yield {
                            "kind": "tool_result",
                            # 并行工具/子代理的结果会乱序回来，靠 id 对上调用方
                            "tool_use_id": block.get("tool_use_id", ""),
                            "content": _cap(text, 8_000),
                            "is_error": bool(block.get("is_error")),
                            "parent": parent,
                        }
            elif kind == "stream_event":
                # partial 模式的原生 SSE 帧。子代理目前不走增量（parent 恒空），
                # 所以增量只当主会话；未知帧（message_start 等）直接吞掉，别当 raw 落库
                inner = evt.get("event") or {}
                it = inner.get("type")
                if it in ("message_start", "message_stop"):
                    streamed.discard((parent, "text"))
                    streamed.discard((parent, "thinking"))
                    if it == "message_start":
                        msg = inner.get("message") or {}
                        usage = _usage(msg.get("usage"))
                        if debug_usage:
                            log.info("usage.message_start %s", _dump_usage(msg.get("usage")))
                        mid = str(msg.get("id") or "")
                        if mid and mid not in api_ids:
                            api_ids.append(mid)
                elif it == "message_delta":
                    # 代理（AM）把完整用量放在 message_delta；标准 API 这里只有
                    # output_tokens。非零字段覆盖，delta 里缺的字段保留 start 的值。
                    raw = inner.get("usage") or {}
                    if debug_usage:
                        log.info("usage.message_delta %s", _dump_usage(raw))
                    for key, val in _usage(raw).items():
                        if val:
                            usage[key] = val
                elif it == "content_block_delta":
                    d = inner.get("delta") or {}
                    dt = d.get("type")
                    if dt == "text_delta" and d.get("text"):
                        streamed.add((parent, "text"))
                        yield {"kind": "text_delta", "text": d["text"], "parent": parent}
                    elif dt == "thinking_delta" and d.get("thinking"):
                        streamed.add((parent, "thinking"))
                        yield {"kind": "thinking_delta", "text": d["thinking"], "parent": parent}
            elif kind == "result":
                result_ok = not evt.get("is_error") and evt.get("subtype") == "success"
                result_usage = _usage(evt.get("usage"))
                terminal = json.dumps(
                    {k: evt.get(k) for k in ("subtype", "terminal_reason", "num_turns", "errors")},
                    ensure_ascii=False,
                )[:500]
                if debug_usage:
                    log.info("usage.result %s", _dump_usage(evt.get("usage")))
                # 上下文用量以 result.usage（上游原文）为准；它缺字段时才退回
                # partial 流（message_delta 的完整用量 > 最后一次 message_start）。
                # message_start 是 CLI 本地估算（MCP 工具定义也算进 input、cache 恒 0），
                # 只当兜底。
                used = result_usage if any(result_usage.values()) else usage
                if any(used.values()):
                    yield {
                        "kind": "usage",
                        "usage": used,
                        "window": window,
                        "parent": parent,
                    }
                yield {
                    "kind": "result",
                    "text": evt.get("result", ""),
                    "is_error": bool(evt.get("is_error")),
                    "parent": parent,
                }
            else:
                yield {"kind": "raw", "event": evt, "parent": parent}
    finally:
        if proc.returncode is None:
            proc.kill()
        stderr = await stderr_task
    rc = await proc.wait()
    ended = time.monotonic()
    # 一轮的耗时拆解：boot=CLI 冷启动（含插件/MCP），ttft=模型首字，run=工具来回+生成。
    # 放在 rc 判断前：失败的轮次同样需要这份拆解来定位卡在哪一段。
    yield {
        "kind": "timing",
        "timing": {
            "exec": round(t_spawn - t0, 3),
            "boot": round((t_init or ended) - t_spawn, 3),
            "ttft": round((t_first or ended) - (t_init or t_spawn), 3),
            "run": round(ended - (t_first or ended), 3),
            "total": round(ended - t0, 3),
            "tool_calls": tool_calls,
            # 一轮里打了几次上游、分别是哪几条 message；排查缓存/计费时刻意留在 timing 里
            "api_calls": len(api_ids),
            "api_ids": api_ids[-3:],
            # init 里的 model / mcp（MCP server 数）/ tools（可用工具定义数）
            **first_at,
            "usage": usage,
            "usage_result": result_usage,
        },
    }
    if rc != 0 and result_ok:
        # 结果已经成功产出，退出码非 0 只是收尾阶段崩溃（偶发），按成功回放
        log.warning("claude 已产出成功结果但退出码 %s，按成功处理：%s", rc, terminal)
    elif rc != 0:
        raise ClaudeError(f"claude -p 退出码 {rc}: {terminal or '(无 result 事件)'} | {stderr[-300:]}")


def _context_mode_mcp_server() -> dict:
    return {
        "type": "stdio",
        "command": "node",
        "args": [_context_mode_server_path(), "--agent", "claude-code"],
    }


def _crg_only_mcp_config(url: str | None = None) -> str | None:
    """严格 MCP 配置：只带 code-review-graph（可选并入 context-mode 只读插件 MCP）。

    url 是 runner 维护的常驻 HTTP server（见 crg_http.py）：stdio 每次都要重新导入
    fastmcp（~4.4s），HTTP 复用已加载的进程，工具定义与 stdio 完全一致。
    没有可用的 URL 时退回 CLAUDE_CONFIG_DIR/.claude.json 里的 stdio 定义（runner
    启动时按 .env 合并好的，不在代码里复制一份，免得两处配置漂移）；取不到返回
    None → 调用方退回全量 MCP。
    context-mode 的 MCP 由插件提供，--strict-mcp-config 会把插件自带 server 排除，
    所以显式并入同一份配置，保证 CRG 与 context-mode 都在。
    """
    if url:
        servers: dict = {"code-review-graph": {"type": "http", "url": url}}
    else:
        cfg = Path(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude").expanduser() / ".claude.json"
        try:
            data = json.loads(cfg.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        server = (data.get("mcpServers") or {}).get("code-review-graph")
        if not server:
            return None
        servers = {"code-review-graph": server}
    if _context_mode_enabled():
        servers["context-mode"] = _context_mode_mcp_server()
    return json.dumps({"mcpServers": servers}, ensure_ascii=False)


def _am_curl_rules(am_url: str | None = None) -> list[str]:
    """agent-memory proxy 注入的只读检索 curl 白名单（方案/评审档共用）。

    memory-bridge（记忆）、skill-bridge（技能检索，proxy 默认只注入只读工具）、
    知识服务 /v3/tools（Wiki/CodeGraph 只读）。只精确放行这三个地址前缀，不放行任意 host。
    """
    am = (am_url or get_settings().am_base_url).rstrip("/")
    kn = get_settings().am_knowledge_base_url.rstrip("/")
    return [
        f"Bash(curl *{am}/memory-bridge/*)",
        f"Bash(curl *{am}/skill-bridge/*)",
        f"Bash(curl *{kn}/v3/tools/*)",
    ]


def _allowed_tools_value(args: list[str]) -> str:
    for i, a in enumerate(args):
        if a == "--allowedTools" and i + 1 < len(args):
            return args[i + 1]
    return ""


def _is_readonly_stage(args: list[str]) -> bool:
    """只读阶段（方案/EGM/评审）：未 skip permissions 且白名单里确实给了 Bash。

    没有 Bash 的 --allowedTools 档（如 egm_job_args）不能开只读 hook，否则会被误授予
    Bash 权限；开发任务走 --dangerously-skip-permissions 也不开。
    """
    if "--dangerously-skip-permissions" in args:
        return False
    rules = [r.strip() for r in _allowed_tools_value(args).split(",") if r.strip()]
    return any(r == "Bash" or r.startswith("Bash(") for r in rules)


def _readonly_curl_prefixes(args: list[str]) -> list[str]:
    """从 --allowedTools 的 AM curl 规则里提取允许的 URL 前缀，供只读 hook 校验 curl。"""
    allowed = _allowed_tools_value(args)
    prefixes: list[str] = []
    for rule in allowed.split(","):
        rule = rule.strip()
        if not (rule.startswith("Bash(curl ") and rule.endswith(")")):
            continue
        pattern = rule[len("Bash(curl ") : -1]
        if pattern.startswith("*"):
            pattern = pattern[1:]
        if pattern.endswith("*"):
            pattern = pattern[:-1]
        if pattern and "*" not in pattern:
            prefixes.append(pattern)
    return prefixes


def plan_args(
    session_id: str,
    resume: bool,
    am_url: str | None = None,
    permission_mode: str | None = None,
    crg_url: str | None = None,
    extra_dirs: list[str] | None = None,
) -> list[str]:
    flag = "--resume" if resume else "--session-id"
    # 问答跑在常驻仓基线目录（多个任务共用的检出），Bash 不能整体放行：
    # 一条写命令就把基线弄脏，后续 fetch/checkout 全被本地改动挡住。
    # 只留只读工具 + agent-memory 的检索 curl：memory-bridge（记忆）、skill-bridge
    # （技能检索，proxy 默认只注入只读工具）、知识服务 /v3/tools（Wiki/CodeGraph 只读）。
    # 后两个由 proxy 注入的 <skill_tools>/<knowledge_tools> 要求用 Bash curl，不放行
    # 模型会反复试探、每次都被审批拒掉，白耗轮次。
    # 需求文档/附件目录在 cwd（基线仓库）之外，必须 --add-dir 才能被 Read；
    # 白名单里没有 Write/Edit/Bash 写命令，基线仓库依旧不可写。
    # am_url 由 runner 从任务 payload 的 claude_env 推出来，跟集成中心配置保持一致。
    argv = [
        "--allowedTools",
        ",".join(
            [
                "Read",
                "Grep",
                "Glob",
                "LS",
                "LSP",
                "Skill",
                _CRG_READ_TOOLS,
                *_context_mode_tools(),
                # 与评审档一致：_READONLY_BASH 含 _GIT_READ；hook 未生效时作为静态兜底
                _READONLY_BASH,
                _OFFICE_READ,
                *_am_curl_rules(am_url),
            ]
        ),
        *_SETTING_SOURCES,
    ]
    for d in extra_dirs or []:
        argv += ["--add-dir", d]
    argv += [flag, session_id]
    # 白名单里只有 code-review-graph 与 context-mode 两个 MCP：其余 server（serena 等）
    # 每轮都要连一次，连上也不可用。--strict-mcp-config 只保留这两个，配置取不到则退回全量。
    # 必须写成 --mcp-config=<json> 单 token：该参数可变长，空格形式会把后面的位置参数
    # （prompt）当成第二个配置值吃掉，CLI 报 "was read as a value of --mcp-config"。
    if get_settings().plan_strict_mcp:
        override = _crg_only_mcp_config(crg_url)
        if override:
            argv += ["--strict-mcp-config", f"--mcp-config={override}"]
    # 操作者可以在输入框下面选模式；缺省不传，保持对话态。
    # 「计划」不透传 CLI 的 --permission-mode plan：2.1.3xx 的 plan 模式在无头会话里改用
    # auto 审批检查，自定义模型名认不出（unrecognized_model），检查失败后工具全被拦
    # （auto_mode_unchecked）整轮报错。改用追加系统提示表达只读调研意图（见 _PLAN_MODE_PROMPT），
    # 只读边界由 PreToolUse 只读 hook 判定，--allowedTools 只读白名单兜底。
    sys_prompt = (
        f"{_PLAN_MODE_PROMPT}\n{_DIALOG_TOOLS_PROMPT}"
        if permission_mode == "plan"
        else _DIALOG_TOOLS_PROMPT
    ) + _context_mode_prompt()
    argv += ["--append-system-prompt", sys_prompt]
    if permission_mode and permission_mode not in ("default", "plan"):
        argv += ["--permission-mode", permission_mode]
    return argv


def dev_args(session_id: str) -> list[str]:
    return [
        "--dangerously-skip-permissions",
        *_SETTING_SOURCES,
        "--session-id",
        session_id,
    ]


def fine_tune_args(session_id: str, resume: bool) -> list[str]:
    """微调回合：写权限同开发任务（--dangerously-skip-permissions），支持线程级会话续跑。"""
    return [
        "--dangerously-skip-permissions",
        *_SETTING_SOURCES,
        "--resume" if resume else "--session-id",
        session_id,
    ]


def _rule_path(p: str) -> str:
    """权限规则里的路径（gitignore 四分法）：家目录内用 ~/，其余绝对路径用 //。"""
    home = os.path.expanduser("~").rstrip("/")
    p = p.rstrip("/")
    if p == home:
        return "~"
    if p.startswith(home + "/"):
        return "~" + p[len(home) :]
    return "/" + p


def egm_plan_args(
    session_id: str,
    resume: bool,
    artifact_dir: str,
    am_url: str | None = None,
    extra_dirs: list[str] | None = None,
) -> list[str]:
    """EGM 方案轮（brainstorm / draft / resolve）。

    与 plan_args 的差别只有两处，但都是硬需求：要开子代理（六视角、评委），
    且要能写产物文件——而 --permission-mode plan 禁写，draft 会写不出 design_draft.md。
    所以这里不用 plan 模式，改用「默认模式 + 白名单」：读不限，写只给产物目录，
    Bash 仅留只读基础命令/只读 git 与 memory-bridge 检索。基线仓库依旧不可写，越界写由 runner 的
    git status 断言兜底。
    """
    flag = "--resume" if resume else "--session-id"
    art = _rule_path(artifact_dir)
    return [
        "--allowedTools",
        ",".join(
            [
                "Read",
                "Grep",
                "Glob",
                "LS",
                "LSP",
                "Agent",
                _CRG_READ_TOOLS,
                *_context_mode_tools(),
                _READONLY_BASH,
                f"Write({art}/**)",
                f"Edit({art}/**)",
                # 与 plan_args 同理：proxy 注入的检索通道都用 Bash curl
                *_am_curl_rules(am_url),
            ]
        ),
        *_SETTING_SOURCES,
        # EGM 支持用 CLAUDE.md 里的 `EGM artifact directory:` 指定产物目录，
        # 无头运行没有项目 CLAUDE.md，改成同一句话走 system prompt
        "--append-system-prompt",
        f"EGM artifact directory: {artifact_dir.rstrip('/')}\n{_EGM_READONLY_PROMPT}{_context_mode_prompt()}",
        # 产物目录在 cwd（基线仓库）之外：不加 --add-dir，白名单写了也进不去
        "--add-dir",
        artifact_dir.rstrip("/"),
        # 插件目录也要显式加进工作区：EGM 的技能会 Read 自己的 docs/resources/agents
        "--add-dir",
        get_settings().egm_plugin_dir,
        # 需求文档/附件目录同理，但只读（没有对应的 Write/Edit 规则）
        *[x for d in (extra_dirs or []) for x in ("--add-dir", d)],
        "--plugin-dir",
        get_settings().egm_plugin_dir,
        flag,
        session_id,
    ]


def egm_review_args(
    session_id: str,
    artifact_dir: str,
    extra_dirs: list[str] | None = None,
    am_url: str | None = None,
) -> list[str]:
    """Goldfish 评审：只读 + 子代理，不写仓库，Bash 仅限只读白名单。

    写权限只给产物目录 —— 主编排要落 consolidated_review_report.md；
    评委本身在 EGM 里是只读角色，子代理继承同一白名单，但至少改不到源码与基线。
    绝不用 --dangerously-skip-permissions：EGM 明确反对拿它绕开评委的权限约束。
    """
    art = _rule_path(artifact_dir)
    return [
        "--allowedTools",
        ",".join(
            [
                "Read",
                "Grep",
                "Glob",
                "LS",
                "LSP",
                "Agent",
                "Skill",
                _CRG_READ_TOOLS,
                *_context_mode_tools(),
                _READONLY_BASH,
                _OFFICE_READ,
                f"Write({art}/**)",
                f"Edit({art}/**)",
                *_am_curl_rules(am_url),
            ]
        ),
        *_SETTING_SOURCES,
        "--append-system-prompt",
        f"EGM artifact directory: {artifact_dir.rstrip('/')}\n{_CRG_PROMPT}\n{_EGM_READONLY_PROMPT}{_context_mode_prompt()}",
        "--add-dir",
        artifact_dir.rstrip("/"),
        "--add-dir",
        get_settings().egm_plugin_dir,
        *[x for d in (extra_dirs or []) for x in ("--add-dir", d)],
        "--plugin-dir",
        get_settings().egm_plugin_dir,
        "--session-id",
        session_id,
    ]


def light_review_args(
    session_id: str,
    artifact_dir: str,
    extra_dirs: list[str] | None = None,
    am_url: str | None = None,
) -> list[str]:
    """轻量方案评审：单评委一轮直评，不加载 EGM 插件。

    对「加个参数」这类小改动，5 阶段多评委要跑近两小时，得不偿失；
    这里只读、只写产物目录。Claude Code 2.1.351 里 Write 工具实际按 Edit 的路径规则判权，
    只写 Write({art}/**) 会被拒（见 review-27 事故），必须同时给出 Edit({art}/**)。
    """
    art = _rule_path(artifact_dir)
    return [
        "--allowedTools",
        ",".join(
            [
                "Read",
                "Grep",
                "Glob",
                "LS",
                "LSP",
                "Skill",
                _CRG_READ_TOOLS,
                *_context_mode_tools(),
                _READONLY_BASH,
                _OFFICE_READ,
                f"Write({art}/**)",
                f"Edit({art}/**)",
                *_am_curl_rules(am_url),
            ]
        ),
        *_SETTING_SOURCES,
        "--append-system-prompt",
        f"EGM artifact directory: {artifact_dir.rstrip('/')}\n{_CRG_PROMPT}\n{_EGM_READONLY_PROMPT}{_context_mode_prompt()}",
        "--add-dir",
        artifact_dir.rstrip("/"),
        *[x for d in (extra_dirs or []) for x in ("--add-dir", d)],
        "--session-id",
        session_id,
    ]


def egm_job_args(session_id: str, artifact_dir: str, work_dir: str | None = None) -> list[str]:
    """EGM 项目级任务（bootstrap / drift）。

    drift 只写产物目录；bootstrap 还要在任务独占的 worktree 里落 README 树，
    所以写权限按调用方给的 work_dir 追加。一律不给 Bash：这两个技能只用读写。
    """
    art = _rule_path(artifact_dir)
    tools = ["Read", "Grep", "Glob", "LS", "Agent", f"Write({art}/**)", f"Edit({art}/**)"]
    if work_dir:
        wd = _rule_path(work_dir)
        tools += [f"Write({wd}/**)", f"Edit({wd}/**)"]
    return [
        "--allowedTools",
        ",".join(tools),
        *_SETTING_SOURCES,
        "--append-system-prompt",
        f"EGM artifact directory: {artifact_dir.rstrip('/')}",
        "--add-dir",
        artifact_dir.rstrip("/"),
        "--add-dir",
        get_settings().egm_plugin_dir,
        "--plugin-dir",
        get_settings().egm_plugin_dir,
        "--session-id",
        session_id,
    ]


def review_args(session_id: str) -> list[str]:
    """MR 初审：禁一切工具——只依据内嵌事实做判定，防改动仓库或被注入触发副作用。

    工具全禁（--tools ""），但模型仍可能对着事实里的文件路径「伸手」发一次工具调用，
    拿到 No such tool available 后才继续作答。不设 --max-turns，由 CLI 默认不限轮次。
    显式给 session id：否则 CLI 新建会话时会额外请求一次「生成会话标题」，
    该后台请求用的模型名可能被代理拒绝，导致整轮 claude -p 直接退出。
    """
    return ["--tools", "", *_SETTING_SOURCES, "--session-id", session_id]
