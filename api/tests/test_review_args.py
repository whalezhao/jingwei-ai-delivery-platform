"""评审档 argv 与提示词：CRG MCP/LSP 优先、只读 Bash 白名单与轮次上限。"""

from __future__ import annotations

import re

from vega.claude import egm_plan_args, egm_review_args, light_review_args, plan_args
from vega.config import get_settings
from vega.runner import EGM_REVIEW_RULES, LIGHT_REVIEW_PROMPT

MCP_READ_TOOLS = [
    "mcp__code-review-graph__get_minimal_context_tool",
    "mcp__code-review-graph__semantic_search_nodes_tool",
    "mcp__code-review-graph__query_graph_tool",
    "mcp__code-review-graph__get_impact_radius_tool",
    "mcp__code-review-graph__list_graph_stats_tool",
    "mcp__code-review-graph__list_repos_tool",
    "mcp__code-review-graph__get_review_context_tool",
    "mcp__code-review-graph__detect_changes_tool",
    "mcp__code-review-graph__cross_repo_search_tool",
    "mcp__code-review-graph__traverse_graph_tool",
    "mcp__code-review-graph__get_docs_section_tool",
    "mcp__code-review-graph__find_large_functions_tool",
    "mcp__code-review-graph__list_flows_tool",
    "mcp__code-review-graph__get_flow_tool",
    "mcp__code-review-graph__get_affected_flows_tool",
    "mcp__code-review-graph__list_communities_tool",
    "mcp__code-review-graph__get_community_tool",
    "mcp__code-review-graph__get_architecture_overview_tool",
    "mcp__code-review-graph__get_wiki_page_tool",
    "mcp__code-review-graph__get_hub_nodes_tool",
    "mcp__code-review-graph__get_bridge_nodes_tool",
    "mcp__code-review-graph__get_knowledge_gaps_tool",
    "mcp__code-review-graph__get_surprising_connections_tool",
    "mcp__code-review-graph__get_suggested_questions_tool",
]

# 建图/嵌入/重构/生成 wiki 会写图谱库或源码，任何只读档都不能放行
MCP_WRITE_TOOLS = [
    "mcp__code-review-graph__build_or_update_graph_tool",
    "mcp__code-review-graph__run_postprocess_tool",
    "mcp__code-review-graph__embed_graph_tool",
    "mcp__code-review-graph__refactor_tool",
    "mcp__code-review-graph__apply_refactor_tool",
    "mcp__code-review-graph__generate_wiki_tool",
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
        for tool in MCP_WRITE_TOOLS:
            assert tool not in tools, tool
        assert "LSP" in tools
        # 评审要读需求文档（docx/xlsx/pptx/pdf）：放行 document skills 与只读解析入口
        assert "Skill" in tools
        for rule in ("Bash(python -m vega.office_read *)", "Bash(python3 -m vega.office_read *)"):
            assert rule in tools, rule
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


def test_light_review_no_max_turns():
    args = light_review_args("sid", "/tmp/art")
    assert "--max-turns" not in args


def test_light_review_prompt_prefers_crg_lsp_and_restricts_bash():
    text = LIGHT_REVIEW_PROMPT.format(design="d.md", baseline="BASE", repo="/repo", art="/art")
    for kw in (
        "mcp__code-review-graph__get_minimal_context_tool",
        "mcp__code-review-graph__semantic_search_nodes_tool",
        "mcp__code-review-graph__query_graph_tool",
        "mcp__code-review-graph__get_impact_radius_tool",
        "repo_root=",
        "不是代码工作树路径",
        "主仓与每个关联仓都要传各自的 repo_root",
        "只读查询",
        "不要尝试建图/更新图",
        "CRG repo_root",
        "代码工作树",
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
        "不是代码工作树路径",
        "主仓与每个关联仓都要传各自的 repo_root",
        "只读查询",
        "不要尝试建图/更新图",
        "CRG repo_root",
        "代码工作树",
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


def _bash_rule_matches(tool: str, cmd: str) -> bool:
    """按 Claude Code 2.1.355 实测的 Bash 权限规则语义匹配。

    复合命令对外层先按 &&/;/| 分段、每段单独匹配（这里只匹配单条命令）。
    只有单一结尾 ` *` 的规则是前缀匹配、参数可省略（`git log *` 匹配 `git log`）；
    含中间 `*` 的规则按通配但字面空格必须存在（`git -C * show-ref *` 不匹配裸
    `git -C <dir> show-ref`）。
    """
    if not (tool.startswith("Bash(") and tool.endswith(")")):
        return False
    pattern = tool[len("Bash(") : -1]
    if pattern.endswith(" *") and pattern.count("*") == 1:
        rx = "^" + re.escape(pattern[:-2]) + "( .*)?$"
    else:
        rx = "^" + re.escape(pattern).replace(r"\*", ".*") + "$"
    return re.match(rx, cmd) is not None


def _any_bash_rule_matches(tools: list[str], cmd: str) -> bool:
    return any(_bash_rule_matches(t, cmd) for t in tools)


READONLY_GIT_BRANCH = [
    "git branch",
    "git branch -a",
    "git branch -r",
    "git branch -vv",
    "git branch -a -vv",
    "git branch -avv",
    "git branch -a --no-color",
    "git -C /tmp/repo branch -a --no-color",
    "git branch --show-current",
    "git -C /tmp/repo branch --show-current",
    "git branch --list 'feature/*'",
    "git branch -a --list 'feature/*'",
    "git branch --contains HEAD",
    "git branch -a --contains origin/main",
    "git -C /tmp/repo branch -r --contains origin/main",
    "git branch --merged origin/main",
    "git branch -a --no-merged",
    "git branch --contains",
    "git branch --contains=HEAD",
    "git branch -a --contains=HEAD",
    "git branch --points-at",
    "git branch --points-at HEAD",
    "git branch --points-at=HEAD",
    "git branch -a --points-at HEAD",
    "git branch -r --points-at HEAD",
    "git branch -a -v --contains HEAD",
    "git branch --merged=origin/main",
    "git -C /tmp/repo branch --no-merged",
    "git -C /tmp/repo branch -r --no-merged origin/main",
    "git -C /tmp/repo tag -l",
    "git -C /tmp/repo tag --points-at HEAD",
    "git -C /tmp/repo tag --points-at=HEAD",
    "git -C /tmp/repo tag --contains HEAD",
    "git -C /tmp/repo tag --contains=HEAD",
    "git -C /tmp/repo tag --no-contains HEAD",
    "git -C /tmp/repo show-ref",
    "git -C /tmp/repo show-ref --head",
    "git -C /tmp/repo cat-file -t HEAD",
    "git -C /tmp/repo cat-file -s HEAD",
    "git -C /tmp/repo cat-file -p HEAD:f.txt",
    "git cat-file -t HEAD",
    "git cat-file -p HEAD",
    "git merge-base --is-ancestor main HEAD",
    "git -C /tmp/repo merge-base --is-ancestor main HEAD",
    "git -C /tmp/repo status",
    "git -C /tmp/repo log",
]

WRITE_GIT_COMMANDS = [
    "git branch -d foo",
    "git branch -D foo",
    "git branch -m old new",
    "git branch -M old new",
    "git branch -c old new",
    "git branch -C old new",
    "git branch -f foo HEAD",
    "git branch -u origin/main",
    "git branch --delete foo",
    "git branch --move old new",
    "git branch --copy old new",
    "git branch --set-upstream-to=origin/main",
    "git branch --unset-upstream",
    "git branch new-branch",
    "git -C /tmp/repo branch -D foo",
    "git -C /tmp/repo branch -m old new",
    "git worktree remove /tmp/wt",
    "git worktree add /tmp/wt main",
    "git worktree prune",
    "git tag -d v1",
    "git tag -a v1 -m x",
    "git tag -f v1",
    "git tag v1",
    "git cat-file --textconv HEAD:f.txt",
    "git cat-file --filters HEAD:f.txt",
    "git cat-file -e HEAD",
    "git grep -O vim foo",
    "git -C /tmp/repo grep -O vim foo",
    "git remote add origin https://example.com/r.git",
    "git remote set-url origin https://example.com/r.git",
    "git remote remove origin",
    "git remote prune origin",
    "git config user.name hacker",
    "git config --set user.name hacker",
    "git config --unset user.name",
    "git config --add foo.bar baz",
    "git reflog expire --all",
    "git reflog delete HEAD@{1}",
    "git stash pop",
    "git stash drop",
    "git submodule update --init",
    "git fetch",
    "git checkout main",
    "git switch main",
    "git pull",
    "git push",
    "git commit -m x",
    "git reset --hard",
    "git clean -fd",
    "rm -rf /tmp/x",
    "sed -i 's/a/b/' f",
    "tee /tmp/out",
    "cd /tmp",
]

READONLY_SHELL = [
    "rg TODO src",
    "tree -L 2",
    "du -sh .",
    "sort -u f",
    "uniq -c f",
    "cut -d: -f1 f",
    "tr a-z A-Z",
    "nl -ba f",
    "tac f",
    "jq '.a' x.json",
    "which git",
    "basename /a/b",
    "dirname /a/b",
    "readlink -f /a/b",
    "xxd f",
    "od -c f",
    "strings f",
    "sha256sum f",
    "md5sum f",
    "date +%s",
    "uname -a",
    "column -t f",
    "cmp a b",
]

FORBIDDEN_SHELL = [
    "env",
    "printenv",
    "python -c 'print(1)'",
    "python3 -c 'print(1)'",
    "node -e 'console.log(1)'",
    "awk '{print}' f",
    "curl http://example.com/x",
]


def test_readonly_git_bash_allowed_and_writes_denied():
    """branch 等只读 git 查询放行；写分支/标签/远端/配置与常用写命令不被任何规则匹配。"""
    all_args = (
        egm_review_args("sid", "/tmp/art"),
        light_review_args("sid", "/tmp/art", extra_dirs=["/tmp/wt"]),
        egm_plan_args("sid", False, "/tmp/art"),
        plan_args("sid", False),
    )
    for args in all_args:
        tools = _tools(args)
        for cmd in READONLY_GIT_BRANCH:
            assert _any_bash_rule_matches(tools, cmd), cmd
        # branch 规则绝不能是开放通配 `git branch *`，否则 `git branch -D x` 也会放行
        assert "Bash(git branch *)" not in tools
        assert "Bash(git -C * branch *)" not in tools
        # git grep 的 -O/--open-files-in-pager 可执行任意命令，不能有任何 grep 规则进白名单
        assert not any(
            t.startswith("Bash(") and "grep" in t.split(")")[0] and "git" in t
            for t in tools
        )
        # 实测 cd 后执行 git 会被 Claude Code 内置安全规则拦截，加 Bash(cd *) 也没用，不放开
        assert "Bash(cd *)" not in tools
        for cmd in WRITE_GIT_COMMANDS:
            assert not _any_bash_rule_matches(tools, cmd), cmd
        # 注：`git branch -l -D x` / `git branch --merged HEAD -D foo` / `git branch --contains HEAD -D foo`
        # / `git tag -l --delete v1` / `git tag --points-at HEAD -d v1` 这类组合会命中列表/过滤
        # 前缀通配，但实测 git 本身以 usage/fatal 拒绝（列表/过滤选项与 -d/-D/-m/-f 互斥），
        # 不会真的删分支或标签；`git cat-file -e` 也不放行（只放 -t/-s/-p）。


def test_readonly_shell_commands_allowed_and_dangerous_denied():
    for args in (
        egm_review_args("sid", "/tmp/art"),
        light_review_args("sid", "/tmp/art", extra_dirs=["/tmp/wt"]),
        egm_plan_args("sid", False, "/tmp/art"),
    ):
        tools = _tools(args)
        for cmd in READONLY_SHELL:
            assert _any_bash_rule_matches(tools, cmd), cmd
        for cmd in FORBIDDEN_SHELL:
            assert not _any_bash_rule_matches(tools, cmd), cmd
