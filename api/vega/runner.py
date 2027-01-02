"""runner 节点进程（可部署任意多台）：长轮询领任务 + 本地执行 claude -p。

启动：VEGA_API_URL=… VEGA_RUNNER_TOKEN=… python -m vega.runner
环境自举：python -m vega.runner bootstrap
本地目录布局：~/vega-workspace/<仓库名>（项目常驻仓库）+ ~/vega-runner/{docs,worktrees}/
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import signal
import tempfile
import time
import socket
import subprocess
import uuid
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

import httpx

from .claude import (
    ClaudeError,
    dev_args,
    fine_tune_args,
    egm_job_args,
    egm_plan_args,
    egm_review_args,
    light_review_args,
    plan_args,
    review_args,
    run_claude,
)
from . import bili, crg_review, preview_runner
from .config import get_settings
from .crg_http import CrgHttpPool
from .numbering import gen_session_id

log = logging.getLogger("vega.runner")

HEARTBEAT_S = 30
EVENT_FLUSH_S = 0.3
EVENT_FLUSH_MAX = 20
# 结果回调：进程内对 TransportError / 5xx 指数退避（1s/2s/4s），仍失败则落盘待发，
# 由后台 result_retry_loop 持续补发，避免一次瞬时网络/DNS 失败让任务永久卡死
RESULT_RETRY_ATTEMPTS = 4
RESULT_RETRY_BASE_S = 1.0
RESULT_RETRY_MAX_S = 8.0
RESULT_RETRY_INTERVAL_S = 15.0
PENDING_RESULT_MAX_BACKOFF_S = 300.0
# SIGTERM/SIGINT 优雅退出：停止认领新任务后最多等待执行中任务这么久（秒）
RUNNER_DRAIN_SECONDS_DEFAULT = 30
_RESUME_PROMPT_NOTE = (
    "\n\n## 续跑说明\n"
    "上一轮执行被中断，工作区已有已提交/未提交进度，请在此基础上继续完成，"
    "不要从头重做；遵守相同 Git 门禁。\n"
)


def _runner_drain_seconds() -> float:
    raw = os.environ.get("RUNNER_DRAIN_SECONDS", "").strip()
    try:
        value = float(raw)
    except ValueError:
        return float(RUNNER_DRAIN_SECONDS_DEFAULT)
    return value if value >= 0 else float(RUNNER_DRAIN_SECONDS_DEFAULT)

# EGM 产物回传上限：design_draft.md 会整份塞进 assistant 消息，太大会把 PlanMessage 撑爆
_EGM_ARTIFACT_CAP = 200_000
# EGM bootstrap 的硬规则：顶层子目录超过 15 个必须先问人。无头跑没法问，
# 直接失败并让人缩小范围，不静默开跑（一次跑到半个仓库的 README 是灾难）
EGM_BOOTSTRAP_MAX_DIRS = 15

# MR 初审口径（照 hermes 从严）：默认可批准，modify 必须是硬伤；输出契约只有一个 JSON
MR_REVIEW_RULES = (
    "你是 MR 初审员，只依据下方给定的 CRG 综合评审报告与源码事实判定代码质量，不管 CI 状态与可合并性（系统另行处理）。"
    "报告包含变更摘要、爆炸范围（受影响文件/符号/调用链/流程/测试/回归面）、确定性风险评分、"
    "按严重程度排序的 CRG 自动发现；请优先核查高风险变更符号与变更区域源码，找出报告尚未覆盖的真实缺陷。"
    '默认结论 approve；只有发现硬伤（逻辑错误、安全问题、明显破坏兼容性）才 modify。'
    "判断问题归属必须以本次 MR diff（target_branch...head sha）为准："
    "目标分支已有或非本次 diff 引入的缺陷标 introduced_by_mr=false，只能写入 summary 提示人工，"
    "不得仅凭 introduced_by_mr=false 的问题判 modify；只有本轮 MR 引入的硬伤才判 modify；"
    "若无法判断是否本轮引入，保守标 introduced_by_mr=true。"
    "CRG 自动体检里的未覆盖符号、流程、大函数等基线存量项不属于本轮 MR 引入，不要据此判 modify。"
    '最终只输出一个 JSON 对象（可带 ```json 围栏），格式：'
    '{"verdict": "approve"|"modify", "summary": "一句话结论", '
    '"issues": [{"file": "路径", "line": 0, "severity": "high|mid|low", '
    '"introduced_by_mr": true|false, "note": "问题说明与修改建议"}]}'
    "（approve 时 issues 为空数组；issues 按严重程度从高到低排列）"
    '环境里没有任何可调用工具：不要尝试执行命令或读文件，读完下面的事实直接给 JSON。'
)


def _parse_verdict(text: str) -> dict:
    """从 claude 输出提取判定 JSON（裸 JSON / 围栏 / 带解释文字都兼容）。不合法抛 ValueError。

    有些上游模型会把自己的工具调用格式（<tool_calls><invoke …>）原样吐成文本 ——
    CLI 不认这段，只能当正文。先把这类 XML 片段剥掉，免得里面的花括号干扰提取。
    """
    cleaned = re.sub(r"<tool_calls>.*?</tool_calls>", "", text or "", flags=re.DOTALL)
    cleaned = re.sub(r"</?(?:tool_calls|invoke|parameter|antml:[a-z_]+)\b[^>]*>", "", cleaned)
    m = re.search(r"\{.*\}", cleaned, re.DOTALL)
    if not m:
        raise ValueError("输出中没有 JSON 对象")
    d = json.loads(m.group(0))
    if d.get("verdict") not in ("approve", "modify"):
        raise ValueError(f"verdict 非法: {d.get('verdict')!r}")
    return {
        "verdict": d["verdict"],
        "summary": str(d.get("summary") or "")[:2000],
        "issues": d.get("issues") or [],
    }


# EGM 适配段。插件已用 --plugin-dir 挂上，但无头运行还有三件事调用方必须说清：
# 跑哪套预设（不指定 Step 时技能会停下来问用户）、产物写哪（Artifact-First 要求落文件）、
# 代码库能不能写（评委与漂移一律只读）。
LIGHT_REVIEW_PROMPT = """你是资深架构评审，只做一轮设计评审（不需要多评委流程）。

设计文档：{design}

{baseline}

要求：
1. 先读设计文档；需要核对实现时按以下顺序检索（代码库只读：不要修改、不要 commit、不要 push）：
   1) 优先用 code-review-graph 的 MCP 工具（mcp__code-review-graph__*）：
      mcp__code-review-graph__get_minimal_context_tool / mcp__code-review-graph__semantic_search_nodes_tool / mcp__code-review-graph__query_graph_tool / mcp__code-review-graph__get_impact_radius_tool；
      调用必须显式传 repo_root=<下方仓库清单里该仓的「CRG repo_root」基线路径>，不是代码工作树路径（评审 cwd 是 worktree，不传或传 worktree 会查空图）；
      主仓与每个关联仓都要传各自的 repo_root 分别检索，不能只看主仓；
      code-review-graph 只做只读查询：不要尝试建图/更新图（相关写工具未放开，会被拒绝），报错或无图时按下面第 3 条降级；
   2) 符号级定位（定义/引用/类型）用 LSP；
   3) 只有 CRG/LSP 报错或明确不可用时，才降级用 Grep/Glob/Read，并在报告里说明降级原因与未覆盖范围。
   仓库清单（代码工作树路径用于 Read/Grep/只读 Bash；CRG repo_root 基线路径用于 code-review-graph 工具）：
{repo}
   设计跨多个仓库时，逐个仓核对实现，并检查「接口契约」在各仓之间是否一致
   （字段名、调用方向、兼容策略）；只核对了部分仓的结论要标注未核实。
2. 允许使用只读 Bash（白名单：grep / ls / cat / head / tail / sed -n / wc / find / diff / stat / file / pwd / echo / realpath / 只读 git，含 branch --contains/--points-at/--merged、cat-file -t/-s/-p、show-ref、tag -l/--points-at/--contains、merge-base --is-ancestor 等），
   用 Write/Edit 工具写产物文件；禁止写/改代码、禁止重定向写文件、禁止 `cd ... && git ...`
   （Claude Code 内置安全规则会拒绝在 cd 后运行 git，即使该命令在只读白名单里；多仓/跨目录一律用 `git -C <仓库路径> git子命令`，
   例如 `git -C <仓库路径> cat-file -p HEAD:<path>`）；
   可用 `;`/`&&` 串联多条白名单内的只读命令（每段都要命中白名单；非 git 只读命令可 `cd <工作区内目录> && 命令`），
   不要写 for/while 循环、不要用 `find -exec`（会被 CLI 拒绝，改用 `rg` 或 `git -C <仓库路径> cat-file -p`）、
   不要读 `~/.m2` 等仓库外依赖缓存、review 中不要调用 skill-bridge 的 curl。
3. 找出两类问题（阻塞项口径从严收窄，不要把「可以更完善」当作阻塞）：
   - 阻塞项：仅限不定死就不能开工的契约级问题——跨仓契约/接口不一致（字段名、调用方向、兼容策略）、
     数据/表结构迁移或状态写入错误、与现网/旧客户端/旧数据的兼容性、安全漏洞、遗漏或违背需求文档的核心功能。
   - 建议：其余一律归建议，包括伪代码级细节（空指针/边界条件/参数顺序/函数签名/命名/结构/补充测试/
     性能微调/示例代码写法）；不得计入 blockers，不要因为可以更完善就阻塞。
   - 修订版方案（rework 版本）评审：只把本轮修订新引入的同类契约级问题列为阻塞项，不重复追细节建议。
4. 每条写清楚：位置（章节/文件）、问题、为什么、怎么改，尽量一句话说清。
5. 把结论写到 {art}/consolidated_review_report.md，格式：

## 阻塞项
- （没有就写「无」）

## 建议
- …

6. 同时必须把结构化结论写到 {art}/findings.json（无阻塞也要写文件），格式：
{{"verdict":"pass|blockers","blockers":[{{"title":"","location":"","problem":"","why":"","fix":""}}],"suggestions":[{{"title":"","location":""}}]}}
   - blockers 为空数组表示通过；有阻塞项时逐条填 blockers；verdict 取 "pass" 或 "blockers"。
"""

EGM_REVIEW_RULES = """[经纬AI研发交付平台无头运行适配]
1) 执行 preset 1（uninterrupted）：五个阶段一次跑完，全程不要向用户提问——这是无头运行，没有人能回答。
2) 设计文档：{target}。代码库检出如下，需要核对实现时逐个读：
{repo}
{baseline}
   仓库清单里每个仓给出两个路径：代码工作树路径用于 Read/Grep/只读 Bash；CRG repo_root 基线路径用于 code-review-graph 工具。
   设计跨多个仓库时，每个仓都要核对其中的改动点，并检查「接口契约」在各仓之间是否一致
   （字段名、调用方向、兼容策略）；只核对了部分仓的结论要标注未核实。
3) 所有报告写到产物目录 {art}，不要写进代码库；代码库只读，不要修改、不要 commit、不要 push。
4) 检索顺序：优先 code-review-graph 的 MCP 工具（mcp__code-review-graph__*：mcp__code-review-graph__get_minimal_context_tool / mcp__code-review-graph__semantic_search_nodes_tool / mcp__code-review-graph__query_graph_tool / mcp__code-review-graph__get_impact_radius_tool）；调用必须显式传 repo_root=<仓库清单里该仓的 CRG repo_root 基线路径>，不是代码工作树路径（评审 cwd 是 worktree，不传或传 worktree 会查空图），主仓与每个关联仓都要传各自的 repo_root 分别检索；code-review-graph 只做只读查询，不要尝试建图/更新图（相关写工具未放开，会被拒绝）。符号级定位用 LSP；只有 CRG/LSP 报错或明确不可用时才降级 Grep/Glob/Read，并在报告里说明降级原因与未覆盖范围。
5) 允许使用只读 Bash（白名单：grep / ls / cat / head / tail / sed -n / wc / find / diff / stat / file / pwd / echo / realpath / 只读 git，含 branch --contains/--points-at/--merged、cat-file -t/-s/-p、show-ref、tag -l/--points-at/--contains、merge-base --is-ancestor 等），并用产物目录的 Write/Edit 写报告；禁止写/改代码、禁止重定向写文件、禁止 `cd ... && git ...`（Claude Code 内置安全规则会拒绝在 cd 后运行 git，即使该命令在只读白名单里；多仓/跨目录一律用 `git -C <仓库路径> git子命令`，例如 `git -C <仓库路径> cat-file -p HEAD:<path>`）；可用 `;`/`&&` 串联多条白名单内的只读命令（每段都要命中白名单；非 git 只读命令可 `cd <工作区内目录> && 命令`），不要写 for/while 循环、不要用 `find -exec`（会被 CLI 拒绝，改用 `rg` 或 `git -C <仓库路径> cat-file -p`）、不要读 `~/.m2` 等仓库外依赖缓存、review 中不要调用 skill-bridge 的 curl。
6) 最后必须产出 consolidated_review_report.md（写在产物目录）。
7) 任何评委读不到 persona / 标准 / 上下文时，按 EGM 规则如实报「未完成评审」，不要编造结论。
8) 阻塞项口径（覆盖 preset 的默认分级）：阻塞项仅限「跨仓契约/接口不一致、数据/表结构迁移或状态写入错误、与现网/旧客户端/旧数据的兼容性、安全漏洞、遗漏或违背需求文档的核心功能」这类不定死就不能开工的问题；伪代码级细节（空指针/边界条件/参数顺序/函数签名/命名/结构/补充测试/性能微调/示例代码写法）一律列为建议，不得计入阻塞项，不要因为可以更完善就阻塞。修订版方案（rework 版本）评审时，只把本轮修订新引入的同类契约级问题列为阻塞项，不重复追细节建议。报告仍需分别列出阻塞项（blocking）与建议（suggestions）。"""

EGM_DRIFT_RULES = """[经纬AI研发交付平台无头运行适配]
1) 设计文档目录：{target}。代码库当前检出在 {repo}，设计里的文件/符号都在这个目录下找。
2) 报告写到产物目录 {art}，不要写进代码库；代码库只读，不要修改、不要 commit、不要 push。
3) 无头运行，没有人能回答提问，也不要建议「补链接」之类的后续动作，直接把差异写进报告。
4) 只报差异；完全一致就写 "No drift detected."。"""

EGM_BOOTSTRAP_RULES = """[经纬AI研发交付平台无头运行适配]
1) 目标根目录：{target}（就是当前检出目录本身）。
2) 目录清单已由平台预扫描确认未超过 15 个子目录，不会再有人回答范围问题，直接按整棵树执行。
3) 产物就是目标目录下的 README.md 文件，直接写进当前检出；平台会把它提交成独立分支并开 MR，不要自己 commit / push。
4) 无头运行，全程不要向用户提问。"""


def _base() -> str:
    return get_settings().api_url.rstrip("/")


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {get_settings().runner_token}"}


def _workdir() -> Path:
    from .config import get_settings

    d = Path(get_settings().runner_home or Path.home() / "vega-runner")
    (d / "repos").mkdir(parents=True, exist_ok=True)
    (d / "worktrees").mkdir(parents=True, exist_ok=True)
    return d


def _workspace() -> Path:
    from .config import get_settings

    d = Path(get_settings().workspace_home or Path.home() / "vega-workspace")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _crg_env() -> dict[str, str]:
    """CRG 子进程的嵌入配置：OpenAI 兼容自建服务（CRG 要求 key 非空）。"""
    s = get_settings()
    env = dict(os.environ)
    env.update(
        {
            "CRG_OPENAI_BASE_URL": s.crg_embedding_base_url,
            "CRG_OPENAI_API_KEY": s.crg_embedding_api_key or "local",
            "CRG_OPENAI_MODEL": s.crg_embedding_model,
            # 嵌入服务慢：缩小 CRG provider 每批 HTTP 条数，避免单次请求超过 120s 超时
            "CRG_OPENAI_BATCH_SIZE": str(s.crg_embedding_batch_size),
            # 非 localhost 地址，CRG 默认会打「云外发」警告
            "CRG_ACCEPT_CLOUD_EMBEDDINGS": "1",
        }
    )
    return env


# 全量嵌入 app 仓约 1378 个节点 ×4s ≈ 1.5h，原来的 3600s 会在完成前被杀；留足余量让后台跑完
_CRG_EMBED_TIMEOUT = 6 * 3600


# 带 token 的远端地址会作为 argv 传给 git；报错时会进日志/任务结果/通知，先把凭据抹掉
# （与 routers/runner_api.scrub_token 同一规则）
_TOKEN_IN_URL = re.compile(r"(oauth2:)[^@\s]+@")


def _scrub(value: str) -> str:
    return _TOKEN_IN_URL.sub(r"\1***@", value)


def _git(
    *args: str,
    cwd: str | Path | None = None,
    check: bool = True,
    stderr_tail: int = 300,
    env: dict[str, str] | None = None,
) -> str:
    r = subprocess.run(
        ["git", *args],
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        env={**os.environ, **env} if env else None,
    )
    if check and r.returncode != 0:
        raise RuntimeError(
            f"git {_scrub(' '.join(args[:3]))} 失败: {_scrub(r.stderr[-stderr_tail:])}"
        )
    return r.stdout


def _resolve_base_ref(git_dir: str, base: str) -> tuple[str, bool]:
    """把基准名解析成 git ref；同名分支优先于 tag，返回 (ref, 是否 tag)。"""
    for prefix, is_tag in (("refs/heads/", False), ("refs/tags/", True)):
        ref = f"{prefix}{base}"
        if _git("--git-dir", git_dir, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", check=False).strip():
            return ref, is_tag
    raise RuntimeError(f"基准分支/tag 不存在：{base}")


_SHA_REF_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")


def _resolve_commit_ref(git_dir: str, ref: str) -> str:
    """把分支名/tag 名/commit sha 解析成可用于 worktree 检出的 ref；分支优先于 tag。"""
    for prefix in ("refs/heads/", "refs/tags/"):
        cand = f"{prefix}{ref}"
        if _git("--git-dir", git_dir, "rev-parse", "--verify", "--quiet", f"{cand}^{{commit}}", check=False).strip():
            return cand
    try:
        _git("--git-dir", git_dir, "cat-file", "-e", f"{ref}^{{commit}}")
    except RuntimeError as exc:
        raise RuntimeError(f"基准 ref/commit 不存在：{ref}") from exc
    return ref


def _claude_config_dir() -> str:
    # 与 llm.py build_claude_env 保持同一来源：runner 侧装插件也必须落在同一个配置目录
    return os.environ.get("VEGA_CLAUDE_CONFIG_DIR", os.path.expanduser("~/.claude-vega"))


class Runner:
    def __init__(self, workdir: Path | None = None, workspace: Path | None = None) -> None:
        # 进程标识：每次启动都不同，API 靠它区分同名 runner 重启前后的任务
        self.boot_id = uuid.uuid4().hex
        self.client = httpx.AsyncClient(
            base_url=_base(),
            headers={**_headers(), "X-Runner-Boot": self.boot_id},
            timeout=httpx.Timeout(60.0, read=60.0),
        )
        self.pending_events: dict[int, list[dict]] = {}
        self.last_flush: dict[int, float] = {}
        # 已上报结果的任务 → 首次上报的状态（done/failed）：保证同一任务只上报一次，
        # done 一旦上报，后续异常路径的 failed 一律丢弃，绝不覆盖成功结果
        self._reported_results: dict[int, str] = {}
        # 待发结果的连续失败次数与下次可重试时间（monotonic），后台补发退避用
        self._pending_failures: dict[int, int] = {}
        self._pending_next_attempt: dict[int, float] = {}
        self.workdir = workdir  # None → 默认 ~/vega-runner；测试注入临时目录
        # 项目常驻仓库根目录：生产 ~/vega-workspace；测试随 workdir 隔离
        self.workspace = workspace or (workdir / "vega-workspace" if workdir else None)
        self._crg_graph_tasks: dict[str, asyncio.Task] = {}
        self._crg_embed_tasks: dict[str, asyncio.Task] = {}
        # 在跑的任务协程：不设并发上限，但要持引用防止被 GC 掉
        self._running: set[asyncio.Task] = set()
        # 共享资源的互斥：同一仓库共用 clone/fetch/worktree，同一需求共用 claude session
        self._repo_locks: dict[str, asyncio.Lock] = {}
        self._req_locks: dict[int, asyncio.Lock] = {}
        # 常驻仓最近一次 fetch 完成的时间（monotonic）：TTL 内重复提问跳过同步
        self._repo_synced: dict[str, float] = {}
        # 对话轮的常驻 CRG HTTP server（按仓复用，进程随 runner 退出清理）
        self._crg_http = CrgHttpPool(env=_crg_env())
        # 优雅退出：收到 SIGTERM/SIGINT 后停止认领新任务，等待执行中任务结束
        self.draining = False
        self._drain_event = asyncio.Event()
        self._preview_manager: preview_runner.PreviewManager | None = None

    @property
    def previews(self) -> preview_runner.PreviewManager:
        if self._preview_manager is None:
            self._preview_manager = preview_runner.PreviewManager(self.workdir or _workdir())
        return self._preview_manager

    async def stop_previews(self) -> None:
        if self._preview_manager is not None:
            await self._preview_manager.stop_all()

    def request_drain(self) -> None:
        """请求排空：不再认领新任务（长轮询立即中断），已领任务继续跑。"""
        if self.draining:
            return
        self.draining = True
        log.info("runner draining: stop claiming new tasks")
        self._drain_event.set()

    async def drain(self, timeout: float | None = None) -> None:
        """等待执行中的任务结束；超过 timeout（默认 RUNNER_DRAIN_SECONDS）则取消残留。"""
        self.request_drain()
        if timeout is None:
            timeout = _runner_drain_seconds()
        if not self._running:
            return
        log.info("draining %d running task(s), timeout=%ss", len(self._running), timeout)
        _done, pending = await asyncio.wait(list(self._running), timeout=timeout)
        if pending:
            log.warning("drain timeout: cancelling %d running task(s)", len(pending))
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

    def _repo_lock(self, url: str) -> asyncio.Lock:
        """同一仓库的 git 操作串行（不同仓库互不影响）。"""
        lock = self._repo_locks.get(url)
        if lock is None:
            lock = self._repo_locks[url] = asyncio.Lock()
        return lock

    def _req_lock(self, requirement_id: int | None) -> asyncio.Lock:
        """同一需求的 plan 轮次串行：多轮共用一条 claude session。"""
        key = requirement_id or 0
        lock = self._req_locks.get(key)
        if lock is None:
            lock = self._req_locks[key] = asyncio.Lock()
        return lock

    # ---------- 与 api 的通信 ----------

    async def heartbeat_loop(self) -> None:
        while True:
            try:
                await self.client.post("/api/runner/heartbeat")
            except Exception:  # noqa: BLE001
                log.warning("heartbeat failed", exc_info=True)
            await asyncio.sleep(HEARTBEAT_S)

    async def worker_loop(self) -> None:
        # 并发数不设上限：一个任务就是一个 claude 子进程，能同时跑几个由上游模型
        # 的并发决定，这里只管领。领取后立刻开后台协程，自己继续长轮询下一个
        while not self.draining:
            req: asyncio.Future | None = None
            wake: asyncio.Future | None = None
            try:
                req = asyncio.ensure_future(
                    self.client.get("/api/runner/next", params={"wait": 25})
                )
                wake = asyncio.ensure_future(self._drain_event.wait())
                done, _pending = await asyncio.wait(
                    {req, wake}, return_when=asyncio.FIRST_COMPLETED
                )
                if wake in done or self.draining:
                    # 排空信号先到：中断长轮询，不再认领新任务
                    req.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await req
                    return
                wake.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await wake
                r = req.result()
                r.raise_for_status()
                task = r.json().get("task")
                if task:
                    log.info("claimed task %s (%s)", task["id"], task["type"])
                    t = asyncio.create_task(self.execute(task))
                    self._running.add(t)
                    t.add_done_callback(self._task_done)
            except asyncio.CancelledError:
                for fut in (req, wake):
                    if fut is not None and not fut.done():
                        fut.cancel()
                raise
            except Exception:  # noqa: BLE001
                log.exception("worker loop error")
                if not self.draining:
                    await asyncio.sleep(3)

    def _task_done(self, t: asyncio.Task) -> None:
        self._running.discard(t)
        # 后台任务没人 await，异常不取出就只剩一条 GC 警告
        if not t.cancelled() and t.exception() is not None:
            log.error("task crashed", exc_info=t.exception())

    async def _flush_events(self, task_id: int, force: bool = False) -> None:
        evts = self.pending_events.get(task_id)
        if not evts:
            return
        now = asyncio.get_event_loop().time()
        # 攒批只针对高频计量帧；其余事件由 _emit 立即 flush。时间兜底保证
        # 长时间静默前最后几帧不会一直压在本地等下一批
        if not force and len(evts) < EVENT_FLUSH_MAX and now - self.last_flush.get(task_id, 0.0) < EVENT_FLUSH_S:
            return
        try:
            await self.client.post(f"/api/runner/tasks/{task_id}/events", json={"events": evts})
            self.pending_events[task_id] = []
            self.last_flush[task_id] = now
        except Exception:  # noqa: BLE001 事件丢了前端还有 DB 兜底
            log.warning("flush events failed for %s", task_id, exc_info=True)

    async def _emit(self, task_id: int, event: dict) -> None:
        self.pending_events.setdefault(task_id, []).append(event)
        # 思考/工具/正文都立即下发（前端打字机与思考链要跟手）；逐 token 的
        # thinking_tokens 与增量帧是高频噪声，按条数 + 时间攒批（0.3s 一帧）
        kind = event.get("kind")
        tick = kind in ("text_delta", "thinking_delta") or (
            kind == "raw" and (event.get("event") or {}).get("subtype") == "thinking_tokens"
        )
        await self._flush_events(task_id, force=not tick)

    # ---------- 结果回调：重试 + 本地持久化待发 ----------

    def _pending_dir(self) -> Path:
        return (self.workdir or _workdir()) / "pending_results"

    def _pending_path(self, task_id: int) -> Path:
        return self._pending_dir() / f"task-{task_id}.json"

    def _save_pending_result(self, task_id: int, body: dict) -> None:
        """原子写入待发结果（先写临时文件再 rename），崩溃/断电不丢半截文件。"""
        d = self._pending_dir()
        d.mkdir(parents=True, exist_ok=True)
        rec = {"task_id": task_id, "body": body, "saved_at": time.time()}
        tmp = d / f".task-{task_id}.{os.getpid()}.tmp"
        tmp.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self._pending_path(task_id))

    def _delete_pending_result(self, task_id: int) -> None:
        with contextlib.suppress(FileNotFoundError):
            self._pending_path(task_id).unlink()

    def _load_pending_results(self) -> list[dict]:
        d = self._pending_dir()
        if not d.is_dir():
            return []
        out: list[dict] = []
        for p in sorted(d.glob("task-*.json")):
            try:
                rec = json.loads(p.read_text(encoding="utf-8"))
                body = rec["body"]
                if not isinstance(body, dict):
                    raise ValueError("body 不是对象")
                out.append({"task_id": int(rec["task_id"]), "body": body})
            except Exception:  # noqa: BLE001 损坏文件跳过，不阻塞其他待发结果
                log.warning("skip malformed pending result file %s", p, exc_info=True)
        return out

    async def _post_result_once(self, task_id: int, body: dict) -> str:
        """投递一次结果。返回 ok（2xx）/ transient（网络错误、5xx、408、429）/ permanent（其他 4xx）。"""
        try:
            r = await self.client.post(f"/api/runner/tasks/{task_id}/result", json=body)
        except (httpx.HTTPError, OSError) as e:
            log.warning("result callback for task %s network error: %s", task_id, repr(e))
            return "transient"
        except Exception as e:  # noqa: BLE001 非预期异常也算瞬时，不能把结果丢掉
            log.warning("result callback for task %s unexpected error: %s", task_id, repr(e))
            return "transient"
        code = getattr(r, "status_code", 200)
        if 200 <= code < 300:
            return "ok"
        if code >= 500 or code in (408, 429):
            log.warning("result callback for task %s got HTTP %s", task_id, code)
            return "transient"
        log.error(
            "result callback for task %s rejected: HTTP %s %s",
            task_id, code, getattr(r, "text", "")[:200],
        )
        return "permanent"

    async def _deliver_with_retry(self, task_id: int, body: dict) -> str:
        delay = RESULT_RETRY_BASE_S
        for attempt in range(1, RESULT_RETRY_ATTEMPTS + 1):
            outcome = await self._post_result_once(task_id, body)
            if outcome != "transient":
                return outcome
            if attempt < RESULT_RETRY_ATTEMPTS:
                log.warning(
                    "result callback for task %s failed (attempt %d/%d), retry in %.1fs",
                    task_id, attempt, RESULT_RETRY_ATTEMPTS, delay,
                )
                await asyncio.sleep(delay)
                delay = min(delay * 2, RESULT_RETRY_MAX_S)
        log.error(
            "result callback for task %s still failing after %d attempts; kept on disk for background retry",
            task_id, RESULT_RETRY_ATTEMPTS,
        )
        return "transient"

    async def _result(self, task_id: int, status: str, error: str | None = None, data: dict | None = None) -> None:
        """上报任务结果。绝不抛异常：瞬时失败会重试并落盘，由后台循环继续补发。"""
        try:
            await self._flush_events(task_id, force=True)
            prior = self._reported_results.get(task_id)
            if prior is not None:
                # 同一任务只认第一次上报：done 已上报时，异常路径补发的 failed 不得覆盖成功结果
                log.warning(
                    "ignore duplicate %s result for task %s (already reported %s)", status, task_id, prior
                )
                return
            if self._pending_path(task_id).exists():
                # 上次调用/上次进程已把该任务结果写盘待发，同样不再接受另一份结果
                log.warning("ignore %s result for task %s: pending result already on disk", status, task_id)
                return
            if status not in ("done", "failed"):
                log.warning("unexpected result status %r for task %s; normalized to failed", status, task_id)
                status = "failed"
            self._reported_results[task_id] = status
            body = {"status": status, "error": error, "data": data or {}}
            try:
                self._save_pending_result(task_id, body)
            except OSError:
                log.exception("failed to persist pending result for task %s; trying direct delivery", task_id)
            outcome = await self._deliver_with_retry(task_id, body)
            if outcome == "ok":
                self._delete_pending_result(task_id)
                log.info("result reported for task %s (%s)", task_id, status)
            elif outcome == "permanent":
                self._delete_pending_result(task_id)
                log.error("result for task %s discarded (rejected by api with %s)", task_id, status)
            else:
                log.warning("result for task %s (%s) left pending on disk for background retry", task_id, status)
        except Exception:  # noqa: BLE001 上报路径自身异常不能冒泡成 failed 覆盖 done
            log.exception("result reporting crashed for task %s (status=%s)", task_id, status)

    async def retry_pending_results(self) -> int:
        """补发本地暂存的待发结果；API 确认（2xx）或永久拒绝（4xx）后删除。返回处理掉的条数。"""
        now = time.monotonic()
        handled = 0
        for rec in self._load_pending_results():
            tid, body = rec["task_id"], rec["body"]
            if now < self._pending_next_attempt.get(tid, 0.0):
                continue
            outcome = await self._post_result_once(tid, body)
            if outcome in ("ok", "permanent"):
                self._delete_pending_result(tid)
                self._pending_failures.pop(tid, None)
                self._pending_next_attempt.pop(tid, None)
                self._reported_results.setdefault(tid, str(body.get("status") or ""))
                handled += 1
                if outcome == "ok":
                    log.info("pending result delivered for task %s (%s)", tid, body.get("status"))
                else:
                    log.error("pending result for task %s dropped (rejected by api)", tid)
                continue
            n = self._pending_failures.get(tid, 0) + 1
            self._pending_failures[tid] = n
            delay = min(RESULT_RETRY_INTERVAL_S * (2 ** (n - 1)), PENDING_RESULT_MAX_BACKOFF_S)
            self._pending_next_attempt[tid] = now + delay
            log.warning(
                "pending result for task %s still undelivered (failure %d); next attempt in %.0fs",
                tid, n, delay,
            )
        return handled

    async def result_retry_loop(self) -> None:
        """后台循环补发待发结果（进程重启后启动时先补发一次）。"""
        while True:
            try:
                await self.retry_pending_results()
            except Exception:  # noqa: BLE001
                log.exception("pending result retry loop error")
            await asyncio.sleep(RESULT_RETRY_INTERVAL_S)

    # ---------- 任务执行 ----------

    async def execute(self, task: dict) -> None:
        tid = task["id"]
        run = asyncio.create_task(self._run_task(task))
        watch = asyncio.create_task(self._watch_cancel(tid))
        done, _ = await asyncio.wait({run, watch}, return_when=asyncio.FIRST_COMPLETED)
        if watch in done and watch.result():
            # 用户点了停止：取消执行协程，run_claude 的 finally 会杀掉 claude 子进程
            run.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await run
            self.pending_events.pop(tid, None)
            self.last_flush.pop(tid, None)
            log.info("task %s cancelled by user", tid)
            return
        watch.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watch
        await run

    async def _run_task(self, task: dict) -> None:
        tid = task["id"]
        t_task = time.monotonic()
        try:
            if task["type"] == "plan_turn":
                # 同一需求的轮次串行：多轮 --resume 同一个 session，并发会互相踩会话文件
                async with self._req_lock(task["payload"].get("requirement_id")):
                    # 等锁的时间单独记：连发几轮时它等于上一轮的时长，串进 prep 会看不出真实准备耗时
                    t_lock = time.monotonic()
                    await self._exec_plan_turn(
                        tid,
                        task["payload"],
                        t_task=t_lock,
                        queue_wait=task.get("queue_wait"),
                        lock_wait=round(t_lock - t_task, 3),
                    )
            elif task["type"] == "dev_task":
                await self._exec_dev_task(tid, task["payload"])
            elif task["type"] == "mr_review":
                await self._exec_mr_review(tid, task["payload"])
            elif task["type"] == "egm_review":
                await self._exec_egm_review(tid, task["payload"])
            elif task["type"] == "egm_job":
                await self._exec_egm_job(tid, task["payload"])
            elif task["type"] == "fine_tune_turn":
                # 同一微调线程×系统串行：多轮共用 worktree 与 claude session
                key = (task["payload"].get("thread_id") or 0) * 100000 + (task["payload"].get("system_id") or 0)
                async with self._req_lock(key):
                    await self._exec_fine_tune_turn(tid, task["payload"])
            elif task["type"] == "preview_start":
                await self._exec_preview_start(tid, task["payload"])
            elif task["type"] == "preview_stop":
                await self._exec_preview_stop(tid, task["payload"])
            else:
                await self._result(tid, "failed", f"未知任务类型 {task['type']}")
        except ClaudeError as e:
            await self._result(tid, "failed", str(e))
        except Exception as e:  # noqa: BLE001
            log.exception("task %s crashed", tid)
            await self._result(tid, "failed", f"{type(e).__name__}: {e}")

    async def _watch_cancel(self, task_id: int) -> bool:
        """执行期间每秒问一次任务状态；用户停止（status=cancelled）就返回 True。"""
        while True:
            await asyncio.sleep(1.0)
            try:
                r = await self.client.get(f"/api/runner/tasks/{task_id}/state")
                if r.json().get("status") == "cancelled":
                    return True
            except Exception:  # noqa: BLE001 轮询失败（网络抖动）不打断执行，下一轮再试
                log.debug("cancel poll failed for %s", task_id, exc_info=True)

    async def _docs_paths(self, payload: dict) -> list[str]:
        """把需求文档原始文件下载到本节点（按需求分目录），返回本地路径清单。

        平台只做传递与下载，解析交给 claude。每次执行都重新下载：
        文档很小，且同名重传后内容可能变了。
        """
        docs = payload.get("docs") or []
        if not docs:
            return []
        base = (self.workdir or _workdir()) / "docs" / f"req-{payload['requirement_id']}"
        base.mkdir(parents=True, exist_ok=True)
        paths: list[str] = []
        for d in docs:
            name = d["filename"].replace("\\", "/").rsplit("/", 1)[-1]  # 只留文件名，防路径穿越
            if not name:
                continue
            r = await self.client.get(f"/api/runner/requirements/{payload['requirement_id']}/docs/{d['id']}/raw")
            r.raise_for_status()
            (base / name).write_bytes(r.content)
            paths.append(str(base / name))
        return paths

    @staticmethod
    def _with_docs(prompt: str, paths: list[str]) -> str:
        if not paths:
            return prompt
        listing = "\n".join(f"- {p}" for p in paths)
        return (
            f"{prompt}\n\n[需求文档已下载到本机（原始文件，未预解析）。先用 Skill 加载 document skills，"
            "再用只读入口解析（固定输出到 stdout，不要写临时文件或改动文档）：]"
            "\n- python -m vega.office_read docx <路径>（含 Word 批注）\n"
            "- python -m vega.office_read xlsx <路径>\n"
            "- python -m vega.office_read pptx <路径>\n"
            "- python -m vega.office_read pdf <路径>\n"
            f"{listing}"
        )

    async def _attachment_paths(self, payload: dict) -> list[str]:
        """下载本轮用户附件；文件名前缀附件 id，避免多轮同名截图相互覆盖。"""
        atts = payload.get("attachments") or []
        if not atts:
            return []
        base = (self.workdir or _workdir()) / "attachments" / f"req-{payload['requirement_id']}"
        base.mkdir(parents=True, exist_ok=True)
        paths: list[str] = []
        for a in atts:
            name = (a.get("filename") or "").replace("\\", "/").rsplit("/", 1)[-1]
            if not name:
                continue
            dest = base / f"{a['id']}-{name}"
            r = await self.client.get(
                f"/api/runner/requirements/{payload['requirement_id']}/attachments/{a['id']}/raw"
            )
            r.raise_for_status()
            dest.write_bytes(r.content)
            paths.append(str(dest))
        return paths

    @staticmethod
    def _with_attachments(prompt: str, paths: list[str]) -> str:
        if not paths:
            return prompt
        listing = "\n".join(f"- {p}" for p in paths)
        return f"{prompt}\n\n[用户本轮上传的附件已下载到本机（图片可直接查看，其他文件请自行读取）：]\n{listing}"

    @staticmethod
    def _repos(payload: dict) -> list[dict]:
        """多仓需求的仓库清单；单仓/旧 payload 回落到顶层 git_http_url。"""
        repos = payload.get("repos") or []
        if repos:
            return repos
        if not payload.get("git_http_url"):
            return []
        return [
            {
                "system_id": payload.get("system_id"),
                "name": payload["git_http_url"].rsplit("/", 1)[-1].removesuffix(".git"),
                "path": "",
                "role": "primary",
                "git_http_url": payload["git_http_url"],
                "default_branch": payload.get("default_branch"),
            }
        ]

    async def _prepare_repos(self, payload: dict) -> list[dict]:
        """逐仓按 base_ref（缺失回落 default_branch）检出基线；单仓失败不拖垮整轮问答。"""
        prepared: list[dict] = []
        for r in self._repos(payload):
            try:
                default_branch = (
                    r.get("default_branch") or payload.get("default_branch") or ""
                ).strip()
                base_ref = (r.get("base_ref") or "").strip() or default_branch
                if not base_ref:
                    raise RuntimeError("仓库缺少基准分支")
                repo_payload = {**payload, **r, "default_branch": default_branch or base_ref}
                url = r["git_http_url"]
                async with self._repo_lock(url):
                    before = self._repo_synced.get(url, 0.0)
                    repo = await self._ensure_project_repo(
                        repo_payload, max_age=get_settings().plan_repo_fetch_ttl
                    )
                    fetched = self._repo_synced.get(url, 0.0) != before
                    if not default_branch or base_ref == default_branch:
                        baseline = repo
                    else:
                        try:
                            baseline = self._ensure_baseline_worktree(repo, base_ref)
                        except RuntimeError:
                            # TTL 内跳过了 fetch，新分支/tag 可能还没拉到本地；强制同步后再解析一次
                            if fetched:
                                raise
                            repo = await self._ensure_project_repo(repo_payload)
                            baseline = self._ensure_baseline_worktree(repo, base_ref)
                    if baseline != repo:
                        self._crg_sync_bg(baseline)
                prepared.append({**r, "repo": str(baseline), "error": ""})
            except Exception as e:  # noqa: BLE001 单个仓不可达不该拖垮整轮问答
                log.warning("仓库不可用：%s", r.get("path"), exc_info=True)
                prepared.append({**r, "repo": "", "error": str(e) or "拉取失败"})
        return prepared

    def _ensure_baseline_worktree(self, repo: Path, base_ref: str) -> Path:
        """把共享常驻仓里某个分支/tag 固定到按 base_ref 复用的独立 worktree。

        不移动共享仓 HEAD：不同 base_ref 的并发任务各自落在不同目录；同一 base_ref 复用目录以共享 CRG 图缓存。
        tag 不可变，分支移动时下一次问答按新 sha 强制检出，_crg_sync 再按 HEAD 差异增量更新图。
        """
        git_dir = str(repo / ".git")
        ref, _is_tag = _resolve_base_ref(git_dir, base_ref)
        sha = _git("--git-dir", git_dir, "rev-parse", f"{ref}^{{commit}}").strip()
        slug = hashlib.sha1(base_ref.encode("utf-8")).hexdigest()[:10]
        wt = repo.parent / ".baselines" / f"{repo.name}-{slug}"
        if wt.exists() and not (wt / ".git").exists():
            shutil.rmtree(wt, ignore_errors=True)
        if not wt.exists():
            wt.parent.mkdir(parents=True, exist_ok=True)
            _git("--git-dir", git_dir, "worktree", "prune", check=False)
            _git("--git-dir", git_dir, "worktree", "add", "--detach", str(wt), sha)
        else:
            _git("--git-dir", git_dir, "worktree", "prune", check=False)
            _git("checkout", "-q", "--detach", "-f", sha, cwd=wt)
        return wt

    def _docs_dir(self, payload: dict) -> str:
        """一个仓都拉不到时的兜底工作目录：需求文档目录——绝不继承 runner 启动目录（那里有 .env）。"""
        d = (self.workdir or _workdir()) / "docs" / f"req-{payload.get('requirement_id')}"
        d.mkdir(parents=True, exist_ok=True)
        return str(d)

    @staticmethod
    def _with_repos(prompt: str, prepared: list[dict]) -> str:
        """多仓（或有仓没拉下来）时把各仓基线写进提示，拉不到的要模型标注未核实。"""
        if not prepared or (len(prepared) == 1 and not prepared[0]["error"]):
            return prompt
        lines = []
        for p in prepared:
            role = "主仓" if p.get("role") == "primary" else "关联仓"
            where = p["repo"] or f"未能检出（{p['error']}）"
            lines.append(f"- {p.get('path') or p.get('name')}（{role}）：基线 {where}")
        return (
            f"{prompt}\n\n[本需求涉及 {len(prepared)} 个仓库，各仓基线如下"
            "（未能检出的仓本轮无法查看，涉及它的结论必须标注「未核实」）：]\n"
            + "\n".join(lines)
            + "\n调用 code-review-graph 工具时：各仓基线绝对路径既是代码检出目录也是该仓的 CRG repo_root，"
            "直接传给 repo_root（不要传其他 worktree 路径）；查关联仓必须把该仓基线绝对路径传给 repo_root；"
            "每个关联仓都要实际检索，不能只看主仓就下结论。"
        )

    # ---------- EGM 产物目录 ----------

    def _egm_dir(self, payload: dict, sub: str = "") -> Path:
        """EGM 产物目录：按需求隔离，跨轮保留（brainstorm → draft → resolve 读同一份）。

        绝不能放在基线仓库里——那是多任务共享的检出，写进去会弄脏它。
        """
        key = f"req-{payload['requirement_id']}" if payload.get("requirement_id") else f"project-{payload.get('system_id')}"
        d = (self.workdir or _workdir()) / "egm" / key
        if sub:
            d = d / sub
        d.mkdir(parents=True, exist_ok=True)
        return d

    @staticmethod
    def _read_artifact(path: Path) -> str:
        try:
            s = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return ""
        return s if len(s) <= _EGM_ARTIFACT_CAP else s[:_EGM_ARTIFACT_CAP] + "\n…（截断）"

    def _egm_artifacts(self, art: Path) -> dict:
        out: dict[str, str] = {}
        for key, name in (("concepts_brief", "concepts_brief.md"), ("design_draft", "design_draft.md")):
            body = self._read_artifact(art / name)
            if body:
                out[key] = body
        return out

    def _egm_prompt(self, payload: dict, art: Path) -> str:
        """给发起技能的那一轮拼上 /egm 指令（egm 字段只在点技能的那一轮下发）。

        egm-resolve 的输入是「目标文档 + 缺陷清单」：把被评审的方案正文写成
        design_draft.md、评审报告写成 findings-<id>.md，让技能按路径读，不在 prompt 里复制全文。
        """
        skill = payload.get("egm") or ""
        if skill == "resolve":
            findings = art / f"findings-{payload.get('egm_review_id')}.md"
            findings.write_text(payload.get("egm_findings") or "", encoding="utf-8")
            design = art / "design_draft.md"
            if payload.get("egm_design_md"):
                design.write_text(payload["egm_design_md"], encoding="utf-8")
            cmd = f"/egm:egm-resolve TargetFile: {design}, LineRange: full file, FindingsList: {findings}"
        elif skill == "draft":
            cmd = "/egm:egm-draft"
        elif skill == "brainstorm":
            cmd = f"/egm:egm-brainstorm {payload.get('egm_target') or ''}".rstrip()
        else:
            return payload["prompt"]
        return f"{cmd}\n\n{payload['prompt']}"

    @staticmethod
    def _assert_baseline_clean(cwd: str) -> None:
        """EGM 方案轮开了一小片写权限（只给产物目录），这里是最后一道防线。

        权限规则若因路径写法不匹配而失效，模型就会静默写进共享基线；弄脏后
        后续 fetch/checkout 全被挡，比任务失败更难查。脏了立刻失败并复原已跟踪
        文件（未跟踪文件只报告不删——可能带着我们不想毁的证据）。
        """
        out = _git("status", "--porcelain", cwd=cwd, check=False).strip()
        if not out:
            return
        _git("checkout", "--", ".", cwd=cwd, check=False)
        paths = ", ".join(line[3:].strip() for line in out.splitlines()[:10])
        raise RuntimeError(f"EGM 轮次写脏了基线仓库（已复原已跟踪文件）：{paths}")

    @staticmethod
    def _am_base(payload: dict) -> str | None:
        """proxy 根地址：claude_env 的 ANTHROPIC_BASE_URL 去掉 /claude-code/<space>。"""
        base = (payload.get("claude_env") or {}).get("ANTHROPIC_BASE_URL", "")
        return base.split("/claude-code/")[0] or None

    async def _exec_plan_turn(
        self,
        task_id: int,
        payload: dict,
        *,
        t_task: float | None = None,
        queue_wait: float | None = None,
        lock_wait: float | None = None,
    ) -> None:
        t_task = t_task or time.monotonic()
        att_paths = await self._attachment_paths(payload)
        doc_paths = await self._docs_paths(payload)
        payload["prompt"] = self._with_attachments(payload["prompt"], att_paths)
        payload["prompt"] = self._with_docs(payload["prompt"], doc_paths)
        prepared = await self._prepare_repos(payload)
        # 全局提示词让方案讨论先用 CRG 查现有实现：图没追上 HEAD 的话工具会报 not_ready
        # 多仓时 cwd 钉主仓基线，其余仓的基线路径由提示词给出（CRG 的 repo_root 传各自的）
        for p in prepared:
            if p["repo"]:
                await self._crg_ready(Path(p["repo"]))
        primary = next((p for p in prepared if p["repo"]), None)
        # 文档/附件与各仓基线都落在会话 cwd 之外：不加 --add-dir，Bash/Read 会被目录边界拦下来，
        # 模型反复换命令重试白耗轮次甚至撞 max-turns；白名单没有 Write/Edit，基线仍然只读。
        repo_dirs = {p["repo"] for p in prepared if p["repo"]}
        read_dirs = sorted(
            {str(Path(p).parent) for p in (*att_paths, *doc_paths)}
            | repo_dirs
            | ({str(self.workspace or _workspace())} if repo_dirs else set())
        )
        payload["cwd"] = primary["repo"] if primary else self._docs_dir(payload)
        payload["prompt"] = self._with_repos(payload["prompt"], prepared)
        resume = payload.get("resume", False)
        egm = payload.get("egm") or ""
        art = self._egm_dir(payload) if egm else None
        if art:
            payload["prompt"] = self._egm_prompt(payload, art)
        # EGM 轮不走 --strict-mcp-config，crg_url 用不上
        if art:
            crg_url, crg_warm = None, "off"
        else:
            crg_url, crg_warm = await self._plan_crg_url(payload.get("cwd"), primary)
            if primary and not crg_url:
                log.warning(
                    "crg MCP 回退 stdio：task=%s repo=%s state=%s",
                    task_id, payload.get("cwd"), crg_warm,
                )

        def args(replay: bool) -> list[str]:
            am_url = self._am_base(payload)
            if art:
                return egm_plan_args(
                    payload["session_id"], replay, str(art), am_url, extra_dirs=read_dirs
                )
            return plan_args(
                payload["session_id"],
                replay,
                am_url,
                payload.get("permission_mode"),
                crg_url,
                extra_dirs=read_dirs,
            )

        started = time.time()
        prep = time.monotonic() - t_task
        try:
            text, timing = await self._run_plan_claude(task_id, args(resume), payload)
        except ClaudeError as e:
            # 会话在 claude 侧丢失（换机器/清配置会让 --resume 永远失败，需求对话被卡死）：
            # 用同一 session id 重建会话重试。resume 轮的 prompt 不带历史上下文，重建后仅缺前文
            if not resume or "No conversation found" not in str(e):
                raise
            await self._emit(task_id, {"kind": "text", "text": "（会话已失效，重建会话后重试）"})
            text, timing = await self._run_plan_claude(task_id, args(False), payload)

        # 一轮的成本拆解：排队 / 准备（拉仓+建图等待）/ CLI 冷启动 / 首字 / 生成。
        # 调优前后对比与线上排障都看这一行，别再加零散埋点。
        log.info(
            "plan_timing %s",
            json.dumps(
                {
                    "task": task_id,
                    "req": payload.get("requirement_id"),
                    "mode": payload.get("mode"),
                    "resume": resume,
                    "perm": payload.get("permission_mode") or "default",
                    "queue_wait": queue_wait,
                    # 等同需求锁的时长（连发几轮时等于上一轮时长），不计入 prep
                    "lock_wait": lock_wait,
                    "prep": round(prep, 3),
                    "prompt_chars": len(payload.get("prompt") or ""),
                    # CRG 走常驻 HTTP（命中）还是每轮 stdio（回退）；看命中率用
                    "mcp_transport": "http" if crg_url else "stdio",
                    # 回退 stdio 时是「后台正在起」还是「刚失败在退避」，别混在一起看
                    "crg_warm": crg_warm,
                    **(timing or {}),
                },
                ensure_ascii=False,
            ),
        )

        data: dict = {"text": text}
        if "<!-- vega:plan:begin" not in text:
            # 模型常把方案写进 CLAUDE_CONFIG_DIR/plans/*.md 而不输出块：把最新那份带上，
            # 平台侧用它兜底成版，免得用户只能追问「新方案呢」
            fallback = self._newest_plan_file(started)
            if fallback:
                data["plan_file_text"] = fallback
        if art:
            data.update(self._egm_artifacts(art))
            # 本轮确实用了 EGM（brainstorm 只出 concepts_brief，也要算「参与过」）
            data["egm"] = egm
            if primary:
                self._assert_baseline_clean(payload["cwd"])
        await self._result(task_id, "done", data=data)

    async def _run_plan_claude(
        self, task_id: int, args: list[str], payload: dict
    ) -> tuple[str, dict | None]:
        chunks: list[str] = []
        final_text = ""
        timing: dict | None = None
        async for evt in run_claude(
            args, payload["claude_env"], cwd=payload.get("cwd"), prompt=payload["prompt"], partial=True
        ):
            # 只累积主会话文本：子 agent（parent 非空）的输出不进 plan 定稿内容
            if evt["kind"] == "text" and not evt.get("parent"):
                chunks.append(evt["text"])
            elif evt["kind"] == "result":
                final_text = evt["text"] or final_text
            elif evt["kind"] == "timing":
                # 只是本轮的耗时拆解，日志里落一行就够，不进直播/回放
                timing = evt.get("timing")
                continue
            await self._emit(task_id, evt)
        return final_text or "".join(chunks), timing

    @staticmethod
    def _dev_cache_env(wd: Path) -> dict[str, str]:
        """开发任务共享的构建缓存（跨任务复用 pre-commit / Maven / pnpm 缓存）。

        每个任务的 HOME 是临时目录；不显式指定时，钩子会重装 pre-commit 环境、
        `--offline` 的 Maven 找不到已缓存依赖。
        """
        cache = wd / ".cache"
        env = {
            "PRE_COMMIT_HOME": str(cache / "pre-commit"),
            "MAVEN_USER_HOME": str(cache / "m2"),
            "MAVEN_OPTS": f"-Dmaven.repo.local={cache / 'm2' / 'repository'}",
            "npm_config_store_dir": str(cache / "pnpm-store"),
        }
        npmrc = Path("/root/.npmrc")
        try:
            if npmrc.exists():
                env["npm_config_userconfig"] = str(npmrc)
        except OSError:
            pass  # 非 root 测试/开发环境没有 /root 读权限，跳过共享 npmrc
        return env

    @staticmethod
    async def _prepare_dev_workspace(wt: Path, env: dict[str, str]) -> None:
        """装前端依赖、预热 Maven 缓存：仓库自带的 pre-commit 钩子要在离线/空 HOME 下也能跑。"""
        run_env = {**os.environ, **env}
        if (wt / "pnpm-lock.yaml").exists() and (wt / "package.json").exists():
            try:
                r = await asyncio.to_thread(
                    subprocess.run,
                    ["pnpm", "install", "--frozen-lockfile", "--prefer-offline"],
                    cwd=str(wt), env=run_env, capture_output=True, text=True, timeout=600,
                )
                if r.returncode != 0:
                    log.warning("pnpm install 失败（任务继续）: %s", (r.stderr or r.stdout)[-300:])
            except (OSError, subprocess.TimeoutExpired):
                log.warning("pnpm install 无法完成（任务继续）", exc_info=True)
        # spotless 钩子固定带 --offline：先在线跑一次同目标，把 parent POM/插件预热进共享 .m2
        cfg = wt / ".pre-commit-config.yaml"
        if (
            (wt / "mvnw").exists()
            and cfg.exists()
            and "spotless-check" in cfg.read_text(encoding="utf-8", errors="ignore")
        ):
            try:
                r = await asyncio.to_thread(
                    subprocess.run,
                    [
                        "./mvnw", "-B", "spotless:check",
                        "-Drevision=nightly-SNAPSHOT", "-DratchetFrom=HEAD", "-q",
                    ],
                    cwd=str(wt), env=run_env, capture_output=True, text=True, timeout=300,
                )
                if r.returncode != 0:
                    log.warning("spotless 缓存预热未通过（任务继续）: %s", (r.stderr or r.stdout)[-300:])
            except (OSError, subprocess.TimeoutExpired):
                log.warning("spotless 缓存预热无法完成（任务继续）", exc_info=True)

    @staticmethod
    def _install_precommit_hooks(wt: Path, env: dict[str, str] | None = None) -> None:
        """把仓库的 pre-commit 钩子装进 worktree（钩子目录是仓库共享的）。"""
        if not (wt / ".pre-commit-config.yaml").exists():
            return
        if not shutil.which("pre-commit"):
            log.warning("worktree 有 .pre-commit-config.yaml，但节点没装 pre-commit，跳过 hooks 安装")
            return
        try:
            # 只装提交阶段的钩子：pre-push 里有「分支必须已合入 nightly」这类人工协作规则，
            # 和平台「master 拉分支 → MR」的流程冲突；提交时的 commit-msg / lint 已经拦过一轮
            r = subprocess.run(
                [
                    "pre-commit", "install", "--install-hooks",
                    "--hook-type", "commit-msg", "--hook-type", "pre-commit",
                ],
                cwd=str(wt),
                env={**os.environ, **(env or {})},
                capture_output=True,
                text=True,
                timeout=300,
            )
            if r.returncode != 0:
                log.warning("pre-commit install 失败: %s", (r.stderr or r.stdout)[-300:])
            # 之前装过全量钩子的仓库可能留着 pre-push：删掉，免得 nightly 规则再次拦推送
            try:
                out = subprocess.run(
                    ["git", "rev-parse", "--git-path", "hooks"],
                    cwd=str(wt), capture_output=True, text=True, timeout=30,
                ).stdout.strip()
                if out:
                    hp = Path(out) if Path(out).is_absolute() else wt / out
                    (hp / "pre-push").unlink(missing_ok=True)
            except (OSError, subprocess.TimeoutExpired):
                log.warning("清理 pre-push 钩子失败", exc_info=True)
        except (OSError, subprocess.TimeoutExpired):
            log.warning("pre-commit install 无法完成", exc_info=True)

    @staticmethod
    def _newest_plan_file(since: float) -> str | None:
        """本轮运行期间新写/改写的 plan 文件（claude plan 模式的产物）。"""
        plans = Path(_claude_config_dir()) / "plans"
        try:
            files = [
                p
                for p in plans.glob("*.md")
                if p.stat().st_mtime >= since - 5 and 0 < p.stat().st_size < 200_000
            ]
        except OSError:
            return None
        if not files:
            return None
        newest = max(files, key=lambda p: p.stat().st_mtime)
        try:
            return newest.read_text(encoding="utf-8")
        except OSError:
            return None

    @staticmethod
    def _repo_slug(url: str) -> str:
        return hashlib.sha1(url.encode()).hexdigest()[:16]

    def _repo_dir(self, url: str) -> Path:
        """项目常驻仓库：~/vega-workspace/<仓库名>；同名不同源时退回 hash 目录，避免串仓。"""
        root = self.workspace or _workspace()
        root.mkdir(parents=True, exist_ok=True)
        name = url.rstrip("/").rsplit("/", 1)[-1]
        if name.endswith(".git"):
            name = name[:-4]
        name = name or self._repo_slug(url)
        dest = root / name
        if dest.exists():
            origin = ""
            if (dest / ".git").exists():
                origin = _git("remote", "get-url", "origin", cwd=dest, check=False).strip()
            if origin != url:
                dest = root / f"{name}-{self._repo_slug(url)[:8]}"
            return dest
        # 旧布局 ~/vega-runner/repos/<sha1> 就地迁移，避免首次整仓重克隆
        legacy = (self.workdir or _workdir()) / "repos" / self._repo_slug(url)
        if (legacy / ".git").exists():
            shutil.move(str(legacy), str(dest))
        return dest

    def _crg_sync(self, repo: Path) -> None:
        """补齐/更新 CRG 图（不含向量）：无图 build；有图按 commit 漂移 update。"""
        if not shutil.which("code-review-graph"):
            return
        env = _crg_env()
        steps: list[list[str]] = []
        if not (repo / ".code-review-graph" / "graph.db").exists():
            steps.append(["build", "--repo", str(repo), "-q"])
        else:
            r = subprocess.run(
                ["code-review-graph", "status", "--repo", str(repo), "--json"],
                capture_output=True, text=True, env=env,
            )
            try:
                st = json.loads(r.stdout)
            except ValueError:
                st = {}
            if st.get("built_at_commit") != st.get("current_sha") or st.get("build_incomplete"):
                steps.append(["update", "--repo", str(repo), "-q"])
        for cmd in steps:
            try:
                r = subprocess.run(["code-review-graph", *cmd], capture_output=True, text=True, env=env, timeout=3600)
                if r.returncode != 0:
                    log.warning("crg %s %s 失败: %s", cmd[0], repo, r.stderr[-300:])
            except (OSError, subprocess.TimeoutExpired):
                log.warning("crg %s %s 失败", cmd[0], repo, exc_info=True)

    def _crg_embed(self, repo: Path) -> None:
        """向量按 text_hash+provider 增量补，重复调用不会重复请求嵌入服务。"""
        if not shutil.which("code-review-graph"):
            return
        started = time.monotonic()
        try:
            r = subprocess.run(
                [
                    "code-review-graph", "embed", "--repo", str(repo),
                    "--provider", "openai", "--model", get_settings().crg_embedding_model,
                    "--wait",
                ],
                capture_output=True, text=True, env=_crg_env(), timeout=_CRG_EMBED_TIMEOUT,
            )
            elapsed = time.monotonic() - started
            if r.returncode != 0:
                log.warning("crg embed %s 失败（%.0fs）: %s", repo, elapsed, r.stderr[-300:])
            else:
                log.info("crg embed %s 完成（%.0fs）: %s", repo, elapsed, (r.stdout or "").strip()[-200:])
        except subprocess.TimeoutExpired:
            log.warning("crg embed %s 超时（%.0fs）", repo, _CRG_EMBED_TIMEOUT)
        except OSError:
            log.warning("crg embed %s 失败", repo, exc_info=True)

    def _crg_embed_bg(self, repo: Path) -> asyncio.Task:
        """后台跑向量补齐；同一仓库同时只留一个任务，连发几轮不重复起 embed 抢写锁。"""
        key = str(repo)
        t = self._crg_embed_tasks.get(key)
        if t and not t.done():
            return t

        async def run() -> None:
            try:
                await asyncio.to_thread(self._crg_embed, repo)
            finally:
                self._crg_embed_tasks.pop(key, None)

        t = asyncio.create_task(run())
        self._crg_embed_tasks[key] = t
        return t

    def _crg_sync_bg(self, repo: Path) -> asyncio.Task | None:
        """后台补齐图与向量，同一仓库不重复启动；返回图任务的引用（调用方可 await）。"""
        key = str(repo)
        t = self._crg_graph_tasks.get(key)
        if t and not t.done():
            return t

        async def run() -> None:
            try:
                await asyncio.to_thread(self._crg_sync, repo)
            finally:
                self._crg_graph_tasks.pop(key, None)
            # 向量慢且不影响工具可用性：图建完再补，别拖住等图的调用方
            self._crg_embed_bg(repo)

        t = asyncio.create_task(run())
        self._crg_graph_tasks[key] = t
        return t

    async def _plan_crg_url(self, cwd: str | None, primary: dict | None) -> tuple[str | None, str]:
        """对话轮 CRG 的常驻 HTTP URL + 预热状态；起不来就本轮回退 stdio。

        冷启（CRG HTTP 就绪上限 45s）不再压在本轮 prep 上：本轮只要不是 ready 就先走 stdio，
        后台把 server 起到就绪，下一轮命中。返回 (url, crg_warm)，后者写进 plan_timing。

        必须在 _crg_ready 之后调用：server 每次工具调用重新打开 graph.db。
        """
        if not primary or not cwd or not get_settings().plan_crg_http:
            return None, "off"
        return await asyncio.to_thread(self._crg_http.url_if_ready, cwd)

    async def _crg_ready(self, repo: Path, timeout: float = 120) -> None:
        """开跑前等图追上 HEAD。有后台建图任务时等它（即使 graph.db 还没落盘）。

        图落后 HEAD 时 CRG 会拒绝回答（stale_graph），所以有图就必须等更新。
        图确实起不来时明确记日志，模型会按提示说明降级，避免静默退回 Grep。
        """
        if not (repo / ".git").exists():
            log.warning("crg 图不可用（仓库无 .git），本轮检索降级 Grep/Read：%s", repo)
            return
        graph = repo / ".code-review-graph" / "graph.db"
        t = self._crg_graph_tasks.get(str(repo))
        if not graph.exists() and not (t and not t.done()):
            log.warning("crg 图尚未建立，本轮检索降级 Grep/Read：%s", repo)
            return
        try:
            if t and not t.done():
                await asyncio.wait_for(t, timeout=timeout)
            else:
                await asyncio.wait_for(asyncio.to_thread(self._crg_sync, repo), timeout=timeout)
        except (TimeoutError, asyncio.TimeoutError):
            log.warning("crg 就绪等待超时 %s", repo)
        except Exception:  # noqa: BLE001 — 建图失败只降级，不拖垮方案讨论
            log.warning("crg 就绪同步失败 %s", repo, exc_info=True)
        if not graph.exists():
            log.warning("crg 图尚未建立（等待 %.0fs 后仍无 graph.db），本轮检索降级 Grep/Read：%s", timeout, repo)

    def _daemon_register(self, repo: Path) -> None:
        """把常驻仓库挂进 crg-daemon（watcher 盯文件变化做增量索引），已挂/无 daemon 则跳过。"""
        if not shutil.which("crg-daemon"):
            return
        try:
            r = subprocess.run(["crg-daemon", "status"], capture_output=True, text=True)
            if str(repo) in r.stdout + r.stderr:
                return
            subprocess.run(["crg-daemon", "add", str(repo)], capture_output=True, text=True)
        except OSError:
            log.warning("crg-daemon 注册 %s 失败", repo, exc_info=True)

    async def _ensure_project_repo(self, payload: dict, max_age: float = 0) -> Path:
        """per-project 常驻仓库：首次 clone，之后显式 URL fetch（token 只进命令行不落盘）。

        HEAD 恒 --detach 在默认分支：这是多个任务共用的只读基线（只读问答直接在里面跑），
        任何想离开默认分支的任务一律用自己的 worktree。
        checkout 还有一个作用：daemon watcher 只认文件变化，光 fetch 不动文件不触发增量索引。
        max_age>0 时，刚同步过的仓库直接复用（连续追问不必每轮都 fetch+checkout）。
        """
        url = payload["git_http_url"]
        repo = self._repo_dir(url)
        if max_age and (repo / ".git").exists():
            last = self._repo_synced.get(url, 0.0)
            if time.monotonic() - last < max_age:
                return repo
        authed = self._with_token(url, payload["git_token"])
        if (repo / ".git").exists():
            # 开发基准可能是 tag，tags 与 heads 一起同步
            _git(
                "fetch", "--prune", authed,
                "+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*", cwd=repo,
            )
        else:
            _git("clone", authed, str(repo))
            _git("remote", "set-url", "origin", url, cwd=repo)
            self._daemon_register(repo)
            # clone 只把远端 HEAD 落成本地分支：先离开该分支再补齐本地 refs。
            # 否则 fetch 会拒绝更新「已检出」的分支，远端 HEAD 不是默认分支时
            # 默认分支根本不在本地（首轮评审/开发任务会直接找不到 ref）
            _git("checkout", "-q", "--detach", "HEAD", cwd=repo)
            _git(
                "fetch", "--prune", authed,
                "+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*", cwd=repo,
            )
        # -f：共享基线是只读副本，但 serena/手工调试会在里面留下改动和未跟踪文件；
        # 不清掉的话 checkout 直接 Abort，所有 EGM/开发任务一起失败。
        _git("checkout", "-q", "--detach", "-f", f"refs/heads/{payload['default_branch']}", cwd=repo)
        # serena MCP 启动即在 cwd 写 .serena/，macOS 会写 .DS_Store：不算模型越界，
        # 写进本地 exclude，否则 _assert_baseline_clean 每轮 EGM 都误判（复原也清不掉未跟踪文件）
        excl = repo / ".git" / "info" / "exclude"
        try:
            lines = excl.read_text(encoding="utf-8").splitlines()
            add = [p for p in (".serena/", ".DS_Store") if p not in lines]
            if add:
                excl.write_text("\n".join([*lines, *add]) + "\n", encoding="utf-8")
        except OSError:
            log.warning("写本地 git exclude 失败", exc_info=True)
        # 迁移到 vega-workspace 后的仓库不在 daemon 配置里，这里兜住（已挂则跳过）
        self._daemon_register(repo)
        self._crg_sync_bg(repo)
        self._repo_synced[url] = time.monotonic()
        return repo

    @staticmethod
    def _worktree_has_progress(wt: Path, base_ref: str) -> bool:
        """续跑判定：worktree 存在且已有进度（未提交/未跟踪改动或领先基线的提交）。"""
        if not (wt / ".git").exists():
            return False
        if _git("status", "--porcelain", cwd=str(wt), check=False).strip():
            return True
        ahead = _git("rev-list", "--count", f"{base_ref}..HEAD", cwd=str(wt), check=False).strip()
        try:
            return int(ahead) > 0
        except ValueError:
            return False

    async def _exec_dev_task(self, task_id: int, payload: dict) -> None:
        payload["prompt"] = self._with_docs(payload["prompt"], await self._docs_paths(payload))
        prompt = payload["prompt"]

        wd = self.workdir or _workdir()
        if self.workdir:
            self.workdir.mkdir(parents=True, exist_ok=True)
        wt = wd / "worktrees" / f"task-{payload['dev_task_id']}"
        branch = payload["branch"]
        base = payload.get("base_branch") or payload["default_branch"]
        base_sha = (payload.get("base_sha") or "").strip()
        resume_requested = payload.get("resume") is True
        resuming = False

        # 同一仓库的 clone/fetch/worktree 串行（git 自己会抢 ref/index 锁）；
        # claude 在各自 worktree 里跑，不受这把锁约束
        async with self._repo_lock(payload["git_http_url"]):
            repo_dir = self._repo_dir(payload["git_http_url"])
            git_dir = str(repo_dir / ".git")
            repo_exists = (repo_dir / ".git").exists()
            if not resume_requested:
                # ① 先清上次失败残留的 worktree：它检出的分支会让常驻仓库 fetch 拒更 ref；
                #    --force 会连未提交改动与未跟踪文件一起删掉，新 worktree 从干净基线开始
                if repo_exists:
                    if wt.exists():
                        _git("--git-dir", git_dir, "worktree", "remove", "--force", str(wt), check=False)
                        if wt.exists():
                            shutil.rmtree(wt)
                    # 目录被外部删掉但 git 登记还在时，worktree add 会报 already registered
                    _git("--git-dir", git_dir, "worktree", "prune", check=False)
                elif wt.exists():
                    shutil.rmtree(wt)  # 旧布局（per-task mirror 时代）残留，无主直接删
            elif not repo_exists and wt.exists():
                shutil.rmtree(wt)  # 常驻仓都没有，无法续跑：按全新流程重来

            # ② 常驻仓库 clone/fetch + detach 默认分支
            await self._ensure_project_repo(payload)

            # ③ worktree 用 detached HEAD：并发任务的 worktree 各自锁着分支的话，
            #    常驻仓库 fetch --prune 全部 heads 会被 git 以「branch checked out」拒绝。
            #    返工接续优先按 base_sha 精确检出（上一轮 MR 的 head），否则沿用基准分支/tag。
            if base_sha:
                await self._ensure_commit(repo_dir, git_dir, payload, base_sha)
                base_ref = base_sha
                base_is_tag = False
            else:
                base_ref, base_is_tag = _resolve_base_ref(git_dir, base)
            if resume_requested:
                resuming = self._worktree_has_progress(wt, base_ref)
                # base_sha 固定基线语义：续跑的 worktree 必须基于该 commit（否则重建到精确基线）
                if resuming and base_sha:
                    try:
                        _git("merge-base", "--is-ancestor", base_ref, "HEAD", cwd=str(wt))
                    except RuntimeError:
                        resuming = False
                if resuming:
                    log.info("resuming dev task %s with existing worktree %s", task_id, wt)
            if not resuming:
                # 正常/无法续跑：清残留后从干净基线新建 worktree
                if repo_exists:
                    if wt.exists():
                        _git("--git-dir", git_dir, "worktree", "remove", "--force", str(wt), check=False)
                        if wt.exists():
                            shutil.rmtree(wt)
                    _git("--git-dir", git_dir, "worktree", "prune", check=False)
                elif wt.exists():
                    shutil.rmtree(wt)
                _git("--git-dir", git_dir, "worktree", "add", "--detach", str(wt), base_ref)
                # preflight：worktree 必须真的落在期望的基线上，不匹配直接失败（绝不降级 master）
                try:
                    expected_sha = base_sha or _git(
                        "--git-dir", git_dir, "rev-parse", f"{base_ref}^{{commit}}"
                    ).strip()
                except RuntimeError:
                    expected_sha = base_sha
                actual_sha = _git("rev-parse", "HEAD", cwd=str(wt)).strip()
                if expected_sha and actual_sha != expected_sha:
                    _git("--git-dir", git_dir, "worktree", "remove", "--force", str(wt), check=False)
                    raise RuntimeError(
                        f"worktree 基线 preflight 失败：期望 {expected_sha}，实际 {actual_sha}"
                    )

        if resuming:
            prompt = f"{prompt}{_RESUME_PROMPT_NOTE}"
        _git("config", "user.name", "经纬AI研发交付平台 Agent", cwd=str(wt))
        _git("config", "user.email", "vega@runner.local", cwd=str(wt))
        cache_env = self._dev_cache_env(wd)
        # 仓库自带 .pre-commit-config.yaml 时先装 hooks：commit-msg / pre-commit 这些规则
        # 在 AI 提交那一刻就生效，不用等流水线跑完才发现（也省一次白跑的 CI）
        self._install_precommit_hooks(wt, cache_env)

        # ④ claude 在 worktree 里干活（只见自己的目录，碰不到别的分支）。
        # 每任务独立 HOME：缓存、历史、工具配置都落在任务自己的目录，任务之间互不可见；
        # CLAUDE_CONFIG_DIR 仍指向共享配置目录（会话续跑与 MCP 条目在那里）。
        # 构建工具缓存（pre-commit/Maven/pnpm）走共享目录：临时 HOME 里它们看不到宿主的缓存。
        home = Path(tempfile.mkdtemp(prefix=f"vega-home-{task_id}-"))
        # 开发任务的 cwd 是 worktree，CRG 按 cwd 找图会落空；显式指向常驻仓的基线图。
        # 图里是基线路径：用法约定仍以工作区源码为准（见 runner-claude.md）。
        env = {
            **cache_env,
            **payload["claude_env"],
            "HOME": str(home),
            "TMPDIR": str(home),
            "CRG_REPO_ROOT": str(repo_dir),
        }
        await self._prepare_dev_workspace(wt, env)
        # 图落后 HEAD 时 CRG 拒绝回答；增量更新通常几秒，最多等 30 秒，等不到就先降级
        await self._crg_ready(repo_dir, timeout=30)
        try:
            async for evt in run_claude(
                dev_args(payload["session_id"]), env, cwd=str(wt), prompt=prompt
            ):
                await self._emit(task_id, evt)
        finally:
            shutil.rmtree(home, ignore_errors=True)

        # ⑤ 校验产出 + rebase 到基线最新 + push（确定性动作，AI 只负责 commit）
        commits = _git("log", "--oneline", f"{base_ref}..HEAD", cwd=str(wt)).strip()
        # 用 tree diff 判断是否存在真实文件改动：空提交（--allow-empty）不算改动。
        # 同时看工作区状态，避免把模型未提交的改动误判成 no_change。
        changed = _git("diff", "--name-only", f"{base_ref}..HEAD", cwd=str(wt)).strip()
        dirty = _git("status", "--porcelain", cwd=str(wt)).strip()
        if not changed and not dirty:
            if payload.get("expect_change") is False:
                async with self._repo_lock(payload["git_http_url"]):
                    _git("--git-dir", git_dir, "worktree", "remove", "--force", str(wt))
                await self._result(task_id, "done", data={"status": "no_change", "branch": ""})
                return
            raise RuntimeError("方案要求本仓库有代码改动，但本次未产生任何文件改动")
        if not commits:
            raise RuntimeError("claude 执行完但分支上没有新提交")
        if not changed:
            raise RuntimeError("claude 执行完但改动未提交到 commit，无法推送")
        # 任务跑几十份，基线可能在期间前进；仓库的 Git-Lint 要求 feature/* 与基线同步，
        # 这里先 rebase 再推，冲突就带着明确原因失败，而不是等 CI 报「落后 N 个提交」。
        # 基准是 tag 时提交不会前进，跳过 fetch/rebase。
        authed = self._with_token(payload["git_http_url"], payload["git_token"])
        if not base_is_tag:
            _git("fetch", authed, base, cwd=str(wt))
            try:
                _git("rebase", "FETCH_HEAD", cwd=str(wt))
            except RuntimeError as exc:
                _git("rebase", "--abort", cwd=str(wt), check=False)
                raise RuntimeError(
                    f"基线 {base} 已前进，自动 rebase 出现冲突，本次改动未推送；需要人工或重跑任务处理"
                ) from exc
        # 推送时把凭据放进临时 credential store：仓库装了 pre-commit 的 pre-push 钩子，
        # 钩子内部会自己 fetch origin/master，没有凭据就会以「比 master 新/旧」为由拒推
        cred_dir = Path(tempfile.mkdtemp(prefix=f"vega-cred-{task_id}-"))
        cred = cred_dir / ".git-credentials"
        host = urlparse(payload["git_http_url"]).netloc
        cred.write_text(f"https://oauth2:{payload['git_token']}@{host}\n", encoding="utf-8")
        cred.chmod(0o600)
        try:
            # 分支为任务独占，重跑时 -B 已重置历史，须强推才是确定性的
            _git(
                "-c", f"credential.helper=store --file={cred}",
                "push", authed, f"HEAD:refs/heads/{branch}", "--force",
                cwd=str(wt), stderr_tail=2000,
            )
        finally:
            shutil.rmtree(cred_dir, ignore_errors=True)

        async with self._repo_lock(payload["git_http_url"]):
            _git("--git-dir", git_dir, "worktree", "remove", "--force", str(wt))
        await self._result(task_id, "done", data={"status": "pushed", "branch": branch, "commits": commits})

    # ---------- 微调（Fine-tune）与预览 ----------

    async def _fine_tune_attachment_paths(self, payload: dict) -> list[str]:
        """下载微调回合附件/标注截图到本机（目录按线程+回合隔离）。"""
        atts = payload.get("attachments") or []
        if not atts:
            return []
        base = (
            (self.workdir or _workdir())
            / "attachments"
            / f"ft-{payload.get('thread_id')}-{payload.get('turn_id')}"
        )
        base.mkdir(parents=True, exist_ok=True)
        paths: list[str] = []
        for a in atts:
            name = (a.get("filename") or "").replace("\\", "/").rsplit("/", 1)[-1]
            if not name:
                continue
            dest = base / f"{a['id']}-{name}"
            r = await self.client.get(
                f"/api/runner/requirements/{payload['requirement_id']}/fine-tune/attachments/{a['id']}/raw"
            )
            r.raise_for_status()
            dest.write_bytes(r.content)
            paths.append(str(dest))
        return paths

    async def _prepare_fine_tune_worktree(
        self, payload: dict
    ) -> tuple[Path, Path, str]:
        """准备微调 worktree（跨轮保留；丢失从分支 HEAD/基线重建；已有未提交改动不丢）。"""
        wd = self.workdir or _workdir()
        if self.workdir:
            self.workdir.mkdir(parents=True, exist_ok=True)
        wt = wd / "worktrees" / f"ft-{payload['thread_id']}-{payload['system_id']}"
        branch = payload["branch"]
        base = payload.get("base_branch") or payload.get("default_branch") or "master"
        base_sha = (payload.get("base_sha") or "").strip()
        existing = bool(payload.get("existing_branch"))
        url = payload["git_http_url"]
        async with self._repo_lock(url):
            await self._ensure_project_repo(payload)
            repo_dir = self._repo_dir(url)
            git_dir = str(repo_dir / ".git")
            if existing:
                ref = f"refs/heads/{branch}"
                present = _git(
                    "--git-dir", git_dir, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", check=False
                ).strip()
                if not present:
                    authed = self._with_token(url, payload.get("git_token", ""))
                    _git(
                        "--git-dir", git_dir, "fetch", authed,
                        f"+refs/heads/{branch}:refs/heads/{branch}", check=False,
                    )
                    present = _git(
                        "--git-dir", git_dir, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", check=False
                    ).strip()
                if not present:
                    raise RuntimeError(f"人工调整分支 {branch} 在远端不存在，无法续跑")
                start_ref = ref
                expected_sha = present
            else:
                if base_sha:
                    await self._ensure_commit(repo_dir, git_dir, payload, base_sha)
                    start_ref = base_sha
                    expected_sha = base_sha
                else:
                    start_ref, _is_tag = _resolve_base_ref(git_dir, base)
                    expected_sha = _git(
                        "--git-dir", git_dir, "rev-parse", f"{start_ref}^{{commit}}"
                    ).strip()
            if wt.exists() and not (wt / ".git").exists():
                shutil.rmtree(wt, ignore_errors=True)
            reused = False
            if (wt / ".git").exists():
                dirty = _git("status", "--porcelain", cwd=str(wt), check=False).strip()
                if dirty:
                    # 上一轮失败留下的未提交改动：保留继续做
                    reused = True
                elif existing:
                    reused = True
                else:
                    ahead = _git(
                        "rev-list", "--count", f"{expected_sha}..HEAD", cwd=str(wt), check=False
                    ).strip()
                    try:
                        reused = int(ahead) > 0
                    except ValueError:
                        reused = False
            if not reused:
                if wt.exists():
                    _git("--git-dir", git_dir, "worktree", "remove", "--force", str(wt), check=False)
                    if wt.exists():
                        shutil.rmtree(wt)
                _git("--git-dir", git_dir, "worktree", "prune", check=False)
                _git("--git-dir", git_dir, "worktree", "add", "--detach", str(wt), start_ref)
                actual = _git("rev-parse", "HEAD", cwd=str(wt)).strip()
                if expected_sha and actual != expected_sha:
                    _git("--git-dir", git_dir, "worktree", "remove", "--force", str(wt), check=False)
                    raise RuntimeError(
                        f"人工调整 worktree 基线 preflight 失败：期望 {expected_sha}，实际 {actual}"
                    )
            elif existing:
                # 干净且已有分支：确保检出到分支最新提交
                dirty = _git("status", "--porcelain", cwd=str(wt), check=False).strip()
                if not dirty:
                    cur = _git("rev-parse", "HEAD", cwd=str(wt), check=False).strip()
                    if expected_sha and cur != expected_sha:
                        _git("checkout", "-q", "--detach", "-f", expected_sha, cwd=str(wt))
            return wt, repo_dir, git_dir

    async def _run_fine_tune_claude(
        self, task_id: int, payload: dict, wt: Path, env: dict[str, str], prompt: str
    ) -> str:
        session_id = payload["session_id"]
        resume = bool(payload.get("resume"))

        async def once(use_resume: bool) -> str:
            chunks: list[str] = []
            final_text = ""
            async for evt in run_claude(
                fine_tune_args(session_id, use_resume),
                env,
                cwd=str(wt),
                prompt=prompt,
                partial=True,
            ):
                if evt["kind"] == "text" and not evt.get("parent"):
                    chunks.append(evt["text"])
                elif evt["kind"] == "result":
                    final_text = evt["text"] or final_text
                elif evt["kind"] == "timing":
                    continue
                await self._emit(task_id, evt)
            return final_text or "".join(chunks)

        try:
            return await once(resume)
        except ClaudeError as e:
            if not resume or "No conversation found" not in str(e):
                raise
            await self._emit(task_id, {"kind": "text", "text": "（会话已失效，基于对话摘要重建会话后重试）"})
            return await once(False)

    async def _exec_fine_tune_turn(self, task_id: int, payload: dict) -> None:
        prompt = payload["prompt"]
        att_paths = await self._fine_tune_attachment_paths(payload)
        prompt = self._with_attachments(prompt, att_paths)
        wt, repo_dir, git_dir = await self._prepare_fine_tune_worktree(payload)
        start_sha = _git("rev-parse", "HEAD", cwd=str(wt)).strip()
        _git("config", "user.name", "经纬AI研发交付平台 Agent", cwd=str(wt))
        _git("config", "user.email", "vega@runner.local", cwd=str(wt))
        wd = self.workdir or _workdir()
        cache_env = self._dev_cache_env(wd)
        self._install_precommit_hooks(wt, cache_env)
        home = Path(tempfile.mkdtemp(prefix=f"vega-ft-{task_id}-"))
        env = {
            **cache_env,
            **payload["claude_env"],
            "HOME": str(home),
            "TMPDIR": str(home),
            "CRG_REPO_ROOT": str(repo_dir),
        }
        await self._prepare_dev_workspace(wt, env)
        await self._crg_ready(repo_dir, timeout=20)
        try:
            text = await self._run_fine_tune_claude(task_id, payload, wt, env, prompt)
        finally:
            shutil.rmtree(home, ignore_errors=True)

        # 未提交的兜底提交（模型常忘记 commit；不让整轮改动白做）
        dirty = _git("status", "--porcelain", cwd=str(wt)).strip()
        if dirty:
            req_code = payload.get("requirement_code") or f"ft-{payload.get('thread_id')}"
            _git("add", "-A", cwd=str(wt))
            _git(
                "-c", "user.name=经纬AI研发交付平台 Agent",
                "-c", "user.email=vega@runner.local",
                "commit", "-m", f"fix({req_code}): 人工调整本轮改动", cwd=str(wt), stderr_tail=2000,
            )
        commits_ahead = _git(
            "rev-list", "--count", f"{start_sha}..HEAD", cwd=str(wt), check=False
        ).strip()
        changed = [
            line.strip()
            for line in _git(
                "diff", "--name-only", f"{start_sha}..HEAD", cwd=str(wt), check=False
            ).splitlines()
            if line.strip()
        ]
        if not commits_ahead or int(commits_ahead) == 0:
            await self._result(
                task_id,
                "done",
                data={
                    "status": "no_change",
                    "branch": payload["branch"],
                    "start_sha": start_sha,
                    "changed_files": [],
                    "text": text,
                    "test_summary": None,
                },
            )
            return
        commit_sha = _git("rev-parse", "HEAD", cwd=str(wt)).strip()
        test_cmd = preview_runner.resolve_test_cmd(wt, payload.get("preview_config") or {})
        test_summary = None
        if test_cmd:
            test_env = {
                "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
                "HOME": str(wd),
                "LANG": os.environ.get("LANG", "C.UTF-8"),
                "CI": "1",
                **cache_env,
            }
            test_summary = await asyncio.to_thread(
                preview_runner.run_test_cmd, test_cmd, wt, test_env
            )
        authed = self._with_token(payload["git_http_url"], payload["git_token"])
        cred_dir = Path(tempfile.mkdtemp(prefix=f"vega-ftcred-{task_id}-"))
        cred = cred_dir / ".git-credentials"
        host = urlparse(payload["git_http_url"]).netloc
        cred.write_text(f"https://oauth2:{payload['git_token']}@{host}\n", encoding="utf-8")
        cred.chmod(0o600)
        try:
            _git(
                "-c", f"credential.helper=store --file={cred}",
                "push", authed, f"HEAD:refs/heads/{payload['branch']}",
                cwd=str(wt), stderr_tail=2000,
            )
        finally:
            shutil.rmtree(cred_dir, ignore_errors=True)
        await self._result(
            task_id,
            "done",
            data={
                "status": "pushed",
                "branch": payload["branch"],
                "commit_sha": commit_sha,
                "start_sha": start_sha,
                "changed_files": changed,
                "test_summary": test_summary,
                "text": text,
            },
        )

    async def _exec_preview_start(self, task_id: int, payload: dict) -> None:
        async def on_progress(phase: str, extra: dict) -> None:
            await self._emit(task_id, {"kind": "preview_progress", "phase": phase, **extra})

        await on_progress("prepare", {"command": "准备人工调整 worktree（拉取/检出分支）"})
        try:
            wt, _repo_dir, _git_dir = await self._prepare_fine_tune_worktree(payload)
        except Exception as e:  # noqa: BLE001 worktree 准备失败也按预览失败回传清晰原因
            await self._result(
                task_id,
                "done",
                data={"status": "failed", "error": f"准备人工调整 worktree 失败：{e}", "log_tail": ""},
            )
            return
        data = await self.previews.start(
            thread_id=int(payload["thread_id"]),
            system_id=int(payload["system_id"]),
            kind=str(payload["kind"]),
            worktree=wt,
            system_preview_config=payload.get("preview_config") or {},
            on_progress=on_progress,
        )
        await self._result(task_id, "done", data=data)

    async def _exec_preview_stop(self, task_id: int, payload: dict) -> None:
        data = await self.previews.stop(
            thread_id=int(payload["thread_id"]),
            system_id=int(payload["system_id"]),
            kind=str(payload["kind"]),
        )
        await self._result(task_id, "done", data=data)

    async def _ensure_commit(self, repo_dir: Path, git_dir: str, payload: dict, sha: str) -> None:
        """确保 commit 存在于常驻仓库：本地没有就尝试从带 token 的远端按 sha 拉取。"""
        try:
            _git("--git-dir", git_dir, "cat-file", "-e", f"{sha}^{{commit}}")
            return
        except RuntimeError:
            pass
        authed = self._with_token(payload["git_http_url"], payload.get("git_token", ""))
        try:
            _git("fetch", "--no-tags", authed, sha, cwd=str(repo_dir))
            _git("--git-dir", git_dir, "cat-file", "-e", f"{sha}^{{commit}}")
        except RuntimeError as exc:
            raise RuntimeError(
                f"base_sha {sha} 在仓库中不存在且无法从远端获取：{exc}"
            ) from exc

    @staticmethod
    def _with_token(url: str, token: str) -> str:
        """https://host/group/repo.git → https://oauth2:token@host/…；非 http(s)（如 file:// 测试远端）原样返回。"""
        if not url.startswith(("http://", "https://")):
            return url
        scheme, rest = url.split("://", 1)
        return f"{scheme}://oauth2:{token}@{rest}"

    @staticmethod
    def _ensure_crg_graph(repo: Path) -> bool:
        """评审 worktree 里没有 CRG 图就现场构建一份（约 1 分钟）。"""
        if (repo / ".code-review-graph" / "graph.db").exists():
            return True
        if not shutil.which("code-review-graph"):
            return False
        try:
            r = subprocess.run(
                ["code-review-graph", "build", "--repo", str(repo), "-q"],
                capture_output=True,
                text=True,
                timeout=600,
            )
            if r.returncode != 0:
                log.warning("crg build (review) %s 失败: %s", repo, (r.stderr or "")[-300:])
            return r.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            log.warning("crg build (review) %s 异常", repo, exc_info=True)
            return False

    @staticmethod
    def _crg_review_context(repo: Path, base: str, files: list[str]) -> tuple[str, str]:
        """变更区域的源码，返回（标题, 正文）。

        评审需要看到「改了什么」，只有 detect-changes 的摘要会退化成按文件名猜。
        CRG 是 uv tool 独立安装的，app 的 venv 里通常 import 不到，由 crg_review
        通过 CLI shebang 找到 CRG 自己的解释器；失败退回 git diff。
        """
        return crg_review.review_context(repo, base, files)

    @staticmethod
    def _crg_analysis(
        repo: Path, base: str, files: list[str], graph_repo: Path | None = None
    ) -> dict:
        return crg_review.collect(
            repo, base, files, graph_repo=graph_repo, context_provider=Runner._crg_review_context
        )

    @staticmethod
    def _crg_diff_fallback(repo: Path, base: str) -> str:
        try:
            diff = _git("diff", "--stat", f"{base}...HEAD", cwd=str(repo))
        except RuntimeError:
            diff = f"（git diff 不可用，base={base}）"
        return f"## git diff --stat（CRG 不可用兜底）\n{diff[:12000]}"

    @staticmethod
    def _crg_report(repo: Path, base: str, files: list[str], graph_repo: Path | None = None) -> str:
        """CRG 综合事实报告（结构化解析后重排，不拼接原始大 JSON）；全不可用时 git diff --stat 兜底。

        repo 是评审用的检出目录（detect-changes 按它的 HEAD 算 diff）；graph_repo
        是图所在的常驻仓库——图的文件路径是绝对的，worktree 借不到它的图，
        所以 impact 单独指向常驻仓库（文件清单是仓库相对路径，两边通用）。
        """
        analysis = Runner._crg_analysis(repo, base, files, graph_repo)
        report = crg_review.render_evidence(analysis)
        if not report:
            report = Runner._crg_diff_fallback(repo, base)
        log.info(
            "crg report %s：%s 字符（detect=%s impact=%s context=%s）",
            repo.name,
            len(report),
            bool(analysis["detect"]),
            bool(analysis["impact"]),
            analysis["context_label"] or "-",
        )
        return report

    async def _exec_mr_review(self, task_id: int, payload: dict) -> None:
        """评审在自己的 detached worktree 里跑：共享检出目录的 HEAD 不动，
        锁只包 fetch 与 worktree 增删，CRG + claude 在锁外执行。

        worktree 里没有常驻仓库的 .code-review-graph 图（图按绝对路径索引，借不过来），
        detect-changes 会退化为 git diff --stat；impact 仍指向常驻仓库。
        评审 claude 是 --disallowedTools *，只吃 prompt 里内嵌的事实、不读工作目录。
        """
        mr = payload["mr"]
        url = payload["git_http_url"]
        wd = self.workdir or _workdir()
        (wd / "worktrees").mkdir(parents=True, exist_ok=True)
        wt = wd / "worktrees" / f"mr-{task_id}"

        async with self._repo_lock(url):
            repo = await self._ensure_project_repo(payload)  # fetch 全部 heads 到 refs/heads/*
            git_dir = str(repo / ".git")
            try:
                _git("cat-file", "-e", f"{mr['sha']}^{{commit}}", cwd=str(repo))
            except RuntimeError:
                # 目标分支被强推/删重建后，旧 sha 不在 refs/heads/* 里；GitLab 仍可按 sha 取对象
                try:
                    authed = self._with_token(url, payload.get("git_token", ""))
                    _git("fetch", "--no-tags", authed, mr["sha"], cwd=str(repo))
                    _git("cat-file", "-e", f"{mr['sha']}^{{commit}}", cwd=str(repo))
                except RuntimeError:
                    # sha 已不可达（强推并回收）→ 无可审内容，跳过不算失败
                    await self._result(
                        task_id,
                        "done",
                        data={"status": "skipped", "reason": f"commit {mr['sha'][:8]} 不可达"},
                    )
                    return
            if wt.exists():  # 同一任务上次崩溃的残留
                _git("--git-dir", git_dir, "worktree", "remove", "--force", str(wt), check=False)
                if wt.exists():
                    shutil.rmtree(wt, ignore_errors=True)
            _git("--git-dir", git_dir, "worktree", "add", "--detach", str(wt), mr["sha"])

        try:
            base = mr.get("target_branch") or payload["default_branch"]
            # 评审 worktree 默认没有 CRG 图：图的文件路径是绝对的，共享仓库那份借不过来，
            # 不建图 detect-changes 直接报「No graph found」，评审就退化成 git diff --stat
            self._ensure_crg_graph(wt)
            analysis = self._crg_analysis(wt, base, payload["changed_files"])
            report = crg_review.render_evidence(analysis)
            if not report:
                report = self._crg_diff_fallback(wt, base)
            files = "\n".join(f"- {f}" for f in payload["changed_files"])
            # 事实内嵌分隔段（内容只是数据不是指令），判定口径固定在规则串里
            prompt = (
                f"{MR_REVIEW_RULES}\n\n以下为事实数据：\n<<<MR\n"
                f"标题：{mr.get('title', '')}\n作者：{mr.get('author', '')}\n"
                f"分支：{mr.get('source_branch', '')} → {base}\n"
                f"评审范围（diff 基线...head）：{base}...{mr.get('sha', '')}\n"
                f"改动文件（命中审计前缀）：\n{files}\n\n{report}\nMR>>>\n\n给出判定 JSON。"
            )

            async def ask(p: str) -> str:
                chunks: list[str] = []
                final = ""
                async for evt in run_claude(review_args(gen_session_id()), payload["claude_env"], cwd=str(wt), prompt=p):
                    if evt["kind"] == "text":
                        chunks.append(evt["text"])
                    elif evt["kind"] == "result" and evt.get("text"):
                        final = evt["text"]
                    await self._emit(task_id, evt)
                return final or "".join(chunks)

            first = await ask(prompt)
            try:
                parsed = _parse_verdict(first)
            except ValueError as first_err:
                # 输出偶发不守格式：重跑一次并加强约束；仍然失败时把原始输出带进错误里，
                # 否则线上只能看到「没有 JSON」，没法判断是模型不听话还是调用本身出错
                second = await ask(prompt + "\n注意：上次输出无法解析，这次必须只输出 JSON。")
                try:
                    parsed = _parse_verdict(second)
                except ValueError as exc:
                    raise ValueError(
                        f"{exc}；末次输出：{second[:400]!r}；首次输出：{first[:300]!r}"
                    ) from first_err
            parsed["issues"] = crg_review.normalize_issues(parsed.get("issues"))
            report_md = crg_review.compose_report(
                analysis,
                parsed,
                {
                    "mr": mr,
                    "base": base,
                    "project_path": payload.get("project_path", ""),
                },
            )
            await self._result(
                task_id,
                "done",
                data={
                    "status": "reviewed",
                    **parsed,
                    "summary": report_md,
                    "head_sha": mr["sha"],
                    "changed_files": payload["changed_files"],
                },
            )
        finally:
            async with self._repo_lock(url):
                _git("--git-dir", git_dir, "worktree", "remove", "--force", str(wt), check=False)
                if wt.exists():
                    shutil.rmtree(wt, ignore_errors=True)
                _git("--git-dir", git_dir, "worktree", "prune", check=False)


# ---------- EGM 项目级任务 ----------

    @contextlib.asynccontextmanager
    async def _worktree_at(self, task_id: int, payload: dict, ref: str, *, tag: str, new_branch: str | None = None):
        """在常驻仓库上开一个本任务独占的 worktree（detach 到 ref，或新建 branch），用完即删。

        常驻仓库本身是只读基线：评审/README 生成都要一个稳定快照，又不能互相
        抢 HEAD，所以一律借 worktree。锁只包 worktree 的增删，claude 在锁外跑。
        """
        url = payload["git_http_url"]
        wd = self.workdir or _workdir()
        (wd / "worktrees").mkdir(parents=True, exist_ok=True)
        wt = wd / "worktrees" / f"{tag}-{task_id}"
        git_dir = ""
        async with self._repo_lock(url):
            repo = await self._ensure_project_repo(payload)
            git_dir = str(repo / ".git")
            if wt.exists():  # 上次崩溃的残留
                _git("--git-dir", git_dir, "worktree", "remove", "--force", str(wt), check=False)
                if wt.exists():
                    shutil.rmtree(wt, ignore_errors=True)
            if new_branch:
                _git("--git-dir", git_dir, "worktree", "add", "-B", new_branch, str(wt), f"refs/heads/{ref}")
            else:
                # ref 可以是分支名、tag 名，也可以是 commit sha：统一解析后再 detach 检出。
                # 上一轮 MR 的 head sha 可能已不在任何本地 ref 上（强推/删分支），
                # 此时像开发任务一样从带 token 的远端按 sha 拉取，再重新解析检出。
                try:
                    resolved = _resolve_commit_ref(git_dir, ref)
                except RuntimeError:
                    if not _SHA_REF_RE.fullmatch(str(ref or "").strip()):
                        raise
                    await self._ensure_commit(repo, git_dir, payload, ref)
                    resolved = _resolve_commit_ref(git_dir, ref)
                _git(
                    "--git-dir", git_dir, "worktree", "add", "--detach", str(wt),
                    resolved,
                )
        try:
            yield wt, repo
        finally:
            async with self._repo_lock(url):
                _git("--git-dir", git_dir, "worktree", "remove", "--force", str(wt), check=False)
                if wt.exists():
                    shutil.rmtree(wt, ignore_errors=True)
                _git("--git-dir", git_dir, "worktree", "prune", check=False)

    @staticmethod
    def _newest(art: Path, pattern: str) -> str:
        files = sorted(art.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
        return Runner._read_artifact(files[0]) if files else ""

    @staticmethod
    def _read_light_findings(path: Path) -> list[dict] | None:
        """读取轻量评审的 findings.json，返回 blockers 列表；缺失/损坏返回 None 交后端解析 Markdown。"""
        raw = Runner._read_artifact(path)
        if not raw.strip():
            return None
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            log.warning("findings.json 解析失败：%s", path)
            return None
        if isinstance(data, dict):
            data = data.get("blockers")
        if not isinstance(data, list) or any(not isinstance(item, dict) for item in data):
            return None
        return data

    @staticmethod
    def _crg_review_state(repo: Path, review_sha: str) -> tuple[bool, str]:
        """评审提示用：基线仓 CRG 图是否可用、是否与评审检出提交一致。

        图建在常驻基线仓的默认分支 HEAD 上（_crg_ready 语义），而评审 worktree
        可能检出 MR/上一轮提交；两者不一致时图结果只能当定位线索，结论要回工作树核对。
        """
        if not (repo / ".code-review-graph" / "graph.db").exists():
            return False, (
                "图不可用（未建立）：该仓按只读降级用 Grep/Glob/Read/LSP 核对，"
                "并在报告说明降级原因与未覆盖范围"
            )
        try:
            head = _git("rev-parse", "HEAD", cwd=str(repo), check=False).strip()
        except Exception:  # noqa: BLE001 非 git 目录按未核实处理
            log.warning("读取 CRG 基线 HEAD 失败：%s", repo, exc_info=True)
            head = ""
        if review_sha and head and head != review_sha:
            log.warning(
                "评审基线 %s 与 CRG 基线仓 HEAD %s 不一致：%s",
                review_sha[:12], head[:12], repo,
            )
            return True, (
                f"图对应基线仓提交 {head[:12]}，与本次评审检出提交 {review_sha[:12]} 不一致（未核实该提交）："
                "图结果仅可作定位线索，结论必须回代码工作树核对；无法核对的部分标注「未核实」并说明降级原因"
            )
        if not head or not review_sha:
            return True, "图已建立但基线提交未核实：结论必须回代码工作树核对，未核实部分标注「未核实」"
        return True, f"图与评审检出提交 {review_sha[:12]} 一致"

    @staticmethod
    def _review_baseline_text(prepared: list[dict]) -> str:
        """评审 prompt 的基线段落：每仓 path@sha + worktree/CRG 基线路径 + 上一轮 MR 改动文件清单。"""
        lines = ["## 评审基线"]
        if prepared:
            for p in prepared:
                path = p.get("path") or p.get("name") or "?"
                sha = p.get("sha") or "?"
                crg_root = p.get("crg_root") or p.get("repo") or "（未知）"
                lines.append(
                    f"- {path}@{sha}（代码工作树：{p['wt']}；CRG repo_root：{crg_root}）"
                )
                if p.get("crg_note"):
                    lines.append(f"  - CRG 状态：{p['crg_note']}")
        else:
            lines.append("- （未检出代码库）")
        prevs = [p for p in prepared if p.get("previous_mr")]
        if prevs:
            lines.append("上一轮 MR 已包含改动文件清单：")
            for p in prevs:
                pm = p["previous_mr"]
                files = pm.get("changed_files") or []
                lines.append(
                    f"- {p.get('path') or p.get('name')}：MR !{pm.get('mr_iid')}"
                    f"（分支 {pm.get('branch')}@{pm.get('sha')}）"
                )
                if files:
                    lines.extend(f"  - {f}" for f in files)
                else:
                    lines.append("  - （未获取到改动文件清单）")
        lines.append(
            "判断设计声称「已落地/保留」时按该基线核对，不要按默认分支 HEAD 判断。"
            "调用 code-review-graph 工具时 repo_root 必须传对应仓的 CRG repo_root 基线路径（不是代码工作树路径）；"
            "图谱返回的路径在基线仓下，读源码与下结论一律回代码工作树核对。"
        )
        return "\n".join(lines)

    async def _exec_egm_review(self, task_id: int, payload: dict) -> None:
        """Goldfish 方案评审：独立 worktree 里只读代码，报告落产物目录。

        不进方案会话——评审的全部价值来自零上下文，进已有会话就没有 Goldfish 了。
        报告文件在 = 评审跑完；不在就是 EGM 自报的「未完成评审」，按 incomplete 记，
        绝不当成通过。
        """
        art = self._egm_dir(payload, f"review-{task_id}")
        # runner 重启重试复用同一 task_id 的产物目录：先清空上次中断残留，
        # 否则旧的 consolidated_review_report.md / findings.json 会被当成本轮结果
        shutil.rmtree(art)
        art.mkdir(parents=True, exist_ok=True)
        design = art / "design.md"
        design.write_text(payload.get("design_md") or "", encoding="utf-8")
        doc_paths = await self._docs_paths(payload)
        light = (payload.get("review_mode") or "egm") == "light"

        chunks: list[str] = []
        final = ""
        # 每个仓一个只读 worktree；单仓检不出只记日志，不让整轮评审失败
        async with contextlib.AsyncExitStack() as stack:
            prepared: list[dict] = []
            for r in self._repos(payload):
                try:
                    ref = (
                        r.get("base_sha")
                        or r.get("base_ref")
                        or r.get("default_branch")
                        or payload.get("default_branch")
                    )
                    if not ref:
                        raise RuntimeError(f"仓库 {r.get('path') or r.get('name')} 缺少默认分支")
                    wt, repo = await stack.enter_async_context(
                        self._worktree_at(
                            task_id,
                            {**payload, **r},
                            ref,
                            tag=f"egm-review-{r.get('system_id') or 'repo'}",
                        )
                    )
                    try:
                        sha = _git("rev-parse", "HEAD", cwd=str(wt)).strip()
                    except Exception:  # noqa: BLE001 非 git 目录/取不到 HEAD 时退回声明的 base_sha
                        sha = r.get("base_sha") or ""
                    prepared.append(
                        {
                            **r,
                            "wt": str(wt),
                            "repo": str(repo),
                            "crg_root": str(repo),
                            "sha": sha,
                        }
                    )
                except Exception:  # noqa: BLE001 单仓不可读不该拖垮整轮评审
                    log.warning("评审 worktree 不可用：%s", r.get("path"), exc_info=True)

            # 评审 cwd 是 worktree 不是基线仓：每个基线仓都并发预热/同步图，
            # 单仓失败只记日志/降级，不拖垮整轮；状态写进提示词避免模型填成 worktree 路径
            async def warm_crg(p: dict) -> None:
                try:
                    await self._crg_ready(Path(p["repo"]))
                except Exception:  # noqa: BLE001 单仓 CRG 失败只降级，不拖垮评审
                    log.warning("评审 CRG 预热失败：%s", p["repo"], exc_info=True)

            await asyncio.gather(*(warm_crg(p) for p in prepared))
            for p in prepared:
                p["crg_ready"], p["crg_note"] = self._crg_review_state(
                    Path(p["repo"]), p.get("sha") or ""
                )

            listing = (
                "\n".join(
                    f"- {p.get('path') or p.get('name')}"
                    f"（{'主仓' if p.get('role') == 'primary' else '关联仓'}）："
                    f"代码工作树 {p['wt']}；CRG repo_root={p['crg_root']}"
                    + (f"（{p['crg_note']}）" if p.get("crg_note") else "")
                    for p in prepared
                )
                or "（未检出代码库，仅审设计文档本身）"
            )
            baseline = self._review_baseline_text(prepared)
            if light:
                prompt = LIGHT_REVIEW_PROMPT.format(
                    design=design, art=art, repo=listing, baseline=baseline
                )
            else:
                prompt = f"/egm:egm-review {design}\n\n" + EGM_REVIEW_RULES.format(
                    target=design, repo=listing, art=art, baseline=baseline
                )
            prompt = self._with_docs(prompt, doc_paths)

            env = payload["claude_env"]
            # 组没配仓库时退到产物目录：没有代码可读，仍能审设计文档本身
            cwd = art
            primary = next(
                (p for p in prepared if p.get("role") == "primary"), prepared[0] if prepared else None
            )
            if primary:
                cwd = Path(primary["wt"])
                # 评审跑在 worktree 里，CRG 按 cwd 找不到图；指向主仓常驻基线的图
                env = {**env, "CRG_REPO_ROOT": primary["repo"]}
            # 关联仓的 worktree 不在主仓 cwd 下：不显式 --add-dir，Bash 只读命令会被工作目录白名单拦
            extra_dirs = [p["wt"] for p in prepared]
            # 需求文档目录同理，只读加入：评审要核对 PRD 功能覆盖
            extra_dirs += sorted({str(Path(p).parent) for p in doc_paths})
            am_url = self._am_base(payload)
            args = (
                light_review_args(
                    gen_session_id(), str(art), extra_dirs=extra_dirs, am_url=am_url
                )
                if light
                else egm_review_args(
                    gen_session_id(), str(art), extra_dirs=extra_dirs, am_url=am_url
                )
            )
            async for evt in run_claude(args, env, cwd=str(cwd), prompt=prompt):
                if evt["kind"] == "text" and not evt.get("parent"):
                    chunks.append(evt["text"])
                elif evt["kind"] == "result" and evt.get("text"):
                    final = evt["text"]
                await self._emit(task_id, evt)

        report = self._read_artifact(art / "consolidated_review_report.md")
        baseline_header = "、".join(
            f"{p.get('path') or p.get('name')}@{p.get('sha')}"
            for p in prepared
            if p.get("sha")
        )
        if report and baseline_header:
            # 报告头部写明本次评审依据的基线，便于人工核对结论对应的提交
            report = f"评审基线：{baseline_header}\n\n{report}"
        data: dict = {
            "status": "reviewed" if report else "incomplete",
            "report_md": report or final or "".join(chunks),
        }
        if light:
            findings = self._read_light_findings(art / "findings.json")
            data["findings"] = findings
            if findings is not None:
                data["status"] = "reviewed"
        await self._result(task_id, "done", data=data)

    async def _exec_egm_job(self, task_id: int, payload: dict) -> None:
        kind = payload.get("kind")
        art = self._egm_dir(payload, f"{kind}-{task_id}")
        if kind == "bootstrap":
            await self._exec_bootstrap(task_id, payload, art)
        elif kind == "drift":
            await self._exec_drift(task_id, payload, art)
        else:
            raise RuntimeError(f"未知 EGM 任务 {kind}")

    async def _exec_bootstrap(self, task_id: int, payload: dict, art: Path) -> None:
        """生成 README 树：产物写专属 worktree，平台提交后推分支（不碰默认分支）。"""
        branch = payload.get("branch") or f"egm/bootstrap-{date.today().isoformat()}"
        async with self._worktree_at(
            task_id, payload, payload["default_branch"], tag="egm-bootstrap", new_branch=branch
        ) as (wt, _repo):
            # EGM 要求「子目录 >15 先问人」。无头跑问不了人，提前失败让人缩小范围
            dirs = [p for p in wt.iterdir() if p.is_dir() and not p.name.startswith(".")]
            if len(dirs) > EGM_BOOTSTRAP_MAX_DIRS:
                raise RuntimeError(
                    f"顶层子目录 {len(dirs)} 个，超过 EGM 上限 {EGM_BOOTSTRAP_MAX_DIRS}，请先缩小范围再跑"
                )
            _git("config", "user.name", "经纬AI研发交付平台 Agent", cwd=str(wt))
            _git("config", "user.email", "vega@runner.local", cwd=str(wt))
            prompt = f"/egm:egm-bootstrap {wt}\n\n" + EGM_BOOTSTRAP_RULES.format(target=wt, repo=wt, art=art)
            args = egm_job_args(gen_session_id(), str(art), work_dir=str(wt))
            async for evt in run_claude(args, payload["claude_env"], cwd=str(wt), prompt=prompt):
                await self._emit(task_id, evt)

            if not _git("status", "--porcelain", cwd=str(wt)).strip():
                raise RuntimeError("bootstrap 没有产出任何文件")
            _git("add", "-A", cwd=str(wt))
            _git("commit", "-qm", "docs: EGM bootstrap 生成目录 README", cwd=str(wt))
            stat = _git("show", "--stat", "--oneline", "HEAD", cwd=str(wt))
            authed = self._with_token(payload["git_http_url"], payload["git_token"])
            _git("push", authed, f"HEAD:refs/heads/{branch}", "--force", cwd=str(wt))

        await self._result(task_id, "done", data={"status": "pushed", "branch": branch, "report_md": stat})

    async def _exec_drift(self, task_id: int, payload: dict, art: Path) -> None:
        """设计 vs 代码漂移：定稿方案先落成临时 docs/designs（只在 worktree 内，不提交）。"""
        async with self._worktree_at(task_id, payload, payload["default_branch"], tag="egm-drift") as (wt, _repo):
            ddir = wt / "docs" / "designs"
            ddir.mkdir(parents=True, exist_ok=True)
            for d in payload.get("designs") or []:
                name = re.sub(r"[^\w.-]+", "_", str(d.get("code") or "design"))[:80]
                (ddir / f"{name}.md").write_text(d.get("content") or "", encoding="utf-8")
            prompt = f"/egm:egm-drift-report {ddir}\n\n" + EGM_DRIFT_RULES.format(target=ddir, repo=wt, art=art)
            args = egm_job_args(gen_session_id(), str(art))
            async for evt in run_claude(args, payload["claude_env"], cwd=str(wt), prompt=prompt):
                await self._emit(task_id, evt)

        # 报告名带日期（{YYYY-MM-DD}_DRIFT_REPORT.md），取最新一份
        report = self._newest(art, "*DRIFT_REPORT*.md")
        await self._result(task_id, "done", data={"status": "done", "report_md": report})


def bootstrap() -> dict[str, list[str]]:
    """runner 节点环境自举：幂等安装工具链，返回 installed/updated/skipped/failed 四列表。

    每步失败只记入 failed 不中断后面步骤（brew 缺失除外——它是其余安装的载体）。
    """
    report: dict[str, list[str]] = {"installed": [], "updated": [], "skipped": [], "failed": []}

    if not shutil.which("brew"):
        raise SystemExit("缺少 Homebrew（brew），请先手动安装 https://brew.sh 再跑 bootstrap")

    def step(name: str, present: bool, install: list[list[str]]) -> None:
        if present:
            report["skipped"].append(name)
            return
        ok = True
        for cmd in install:
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode != 0:
                log.warning("安装 %s 失败: %s", name, (r.stderr or r.stdout)[-300:])
                ok = False
        report["installed" if ok else "failed"].append(name)

    step("node", bool(shutil.which("node")), [["brew", "install", "node"]])
    step("jq", bool(shutil.which("jq")), [["brew", "install", "jq"]])
    step("ast-grep", bool(shutil.which("ast-grep")), [["brew", "install", "ast-grep"]])
    step("uv", bool(shutil.which("uv")), [["brew", "install", "uv"]])
    step("code-review-graph", bool(shutil.which("code-review-graph")), [["uv", "tool", "install", "code-review-graph"]])
    step("serena", bool(shutil.which("serena")), [["uv", "tool", "install", "serena-agent"]])
    step("jdtls", bool(shutil.which("jdtls")), [["brew", "install", "jdtls"]])
    step("typescript-language-server", bool(shutil.which("typescript-language-server")),
         [["npm", "install", "-g", "typescript", "typescript-language-server"]])
    step("pyright", bool(shutil.which("pyright")), [["npm", "install", "-g", "pyright"]])
    step("claude-cli", bool(shutil.which("claude")), [["npm", "install", "-g", "@anthropic-ai/claude-code"]])

    # crg-daemon：装完 code-review-graph 才有；没起来就拉起来
    try:
        r = subprocess.run(["crg-daemon", "status"], capture_output=True, text=True)
        if "running" in (r.stdout + r.stderr).lower():
            report["skipped"].append("crg-daemon")
        else:
            subprocess.run(["crg-daemon", "start"], capture_output=True, text=True)
            report["installed"].append("crg-daemon")
    except FileNotFoundError:
        # uv tool 装完要新 shell 才在 PATH 上，重跑一次 bootstrap 即可
        report["skipped"].append("crg-daemon")

    _bootstrap_plugins(report)
    _sync_document_skills(report)
    _merge_mcp_servers(_claude_config_dir())
    return report


DOCUMENT_SKILLS = ("xlsx", "docx", "pptx", "pdf")
DOCUMENT_SKILLS_SRC = "/opt/document-skills"


def _tree_digest(root: Path) -> dict[str, str]:
    """相对路径 → 内容 sha256；用来判断技能目录是否与镜像内置版本一致。"""
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _sync_document_skills(report: dict[str, list[str]], src: str | Path | None = None) -> None:
    """把镜像内置的 document skills 幂等同步到 CLAUDE_CONFIG_DIR/skills/<name>/。

    claude-config 是持久卷，已有卷不会随镜像更新，所以每次 runner 启动都同步一次：
    源目录不存在（宿主机节点）直接跳过；源同步到新目录记 installed，覆盖旧内容记 updated。
    """
    source = Path(src or os.environ.get("VEGA_DOCUMENT_SKILLS_DIR") or DOCUMENT_SKILLS_SRC)
    if not source.is_dir():
        return
    skills_dir = Path(_claude_config_dir()) / "skills"
    for name in DOCUMENT_SKILLS:
        s = source / name
        if not s.is_dir():
            continue
        d = skills_dir / name
        try:
            if d.is_dir() and _tree_digest(d) == _tree_digest(s):
                report["skipped"].append(f"skill-{name}")
                continue
            existed = d.exists()
            tmp = skills_dir / f".{name}.tmp-{uuid.uuid4().hex[:8]}"
            shutil.copytree(s, tmp)
            if d.is_dir():
                shutil.rmtree(d)
            elif existed:
                d.unlink()
            tmp.rename(d)
            report["updated" if existed else "installed"].append(f"skill-{name}")
        except OSError as exc:
            log.warning("同步 document skill %s 失败: %s", name, exc)
            report["failed"].append(f"skill-{name}")


RUNNER_CLAUDE_MD_SRC = "/opt/runner-claude.md"


def _sync_runner_prompt(report: dict[str, list[str]], src: str | Path | None = None) -> None:
    """把镜像内置全局提示词幂等同步到 CLAUDE_CONFIG_DIR/CLAUDE.md。

    claude-config 是持久卷，已有卷不会随镜像更新，所以每次 runner 启动都同步一次：
    内容一致跳过，不一致原子覆盖；源文件不存在（宿主机节点）直接跳过；不动卷里其他文件。
    """
    source = Path(src or os.environ.get("VEGA_RUNNER_CLAUDE_MD") or RUNNER_CLAUDE_MD_SRC)
    if not source.is_file():
        return
    target = Path(_claude_config_dir()) / "CLAUDE.md"
    tmp = target.with_name(f".CLAUDE.md.tmp-{uuid.uuid4().hex[:8]}")
    try:
        data = source.read_bytes()
        if target.is_file() and target.read_bytes() == data:
            report["skipped"].append("runner-prompt")
            return
        existed = target.exists()
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_bytes(data)
        tmp.replace(target)
        report["updated" if existed else "installed"].append("runner-prompt")
    except OSError as exc:
        with contextlib.suppress(OSError):
            tmp.unlink()
        log.warning("同步 runner 全局提示词失败: %s", exc)
        report["failed"].append("runner-prompt")


RTK_HOOK_SRC = "/opt/runner-rtk-hook"
READONLY_HOOK_SRC = "/opt/runner-readonly-hook"
PLUGIN_MARKETPLACE = "vega-plugins"
CONTEXT_MODE_PLUGIN = "context-mode@vega-plugins"


def _env_truthy(name: str) -> bool:
    return (os.environ.get(name) or "").strip().lower() in ("1", "true", "yes", "on")


def _read_settings(path: Path) -> dict | None:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log.warning("settings.json 解析失败，跳过更新: %s", path)
        return None
    if not isinstance(data, dict):
        log.warning("settings.json 不是 JSON 对象，跳过更新: %s", path)
        return None
    return data


def _write_settings(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{uuid.uuid4().hex[:8]}")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)
    except OSError:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def _is_rtk_hook_cmd(cmd: str) -> bool:
    return cmd == RTK_HOOK_SRC or Path(cmd).name == "runner-rtk-hook"


def _is_readonly_hook_cmd(cmd: str) -> bool:
    return cmd == READONLY_HOOK_SRC or Path(cmd).name in (
        "runner-readonly-hook",
        "runner-readonly-hook.sh",
    )


def _hook_rank(cmd: str) -> int | None:
    """受管 Bash hook 的固定顺序：rtk 在前、只读策略在后；其它 hook 排在前面。"""
    if _is_rtk_hook_cmd(cmd):
        return 0
    if _is_readonly_hook_cmd(cmd):
        return 1
    return None


def _sync_pre_tool_hook(
    report: dict[str, list[str]],
    *,
    label: str,
    command: str,
    enabled: bool,
    is_ours,  # noqa: ANN001 - 判定 settings 里哪条 hook 是我们在管的
) -> None:
    """把一条 Bash PreToolUse hook 幂等合并进 CLAUDE_CONFIG_DIR/settings.json。

    卷里的 settings.json 可能还有插件/主题/其他 hook，只增删我们自己的 hook；
    内容无变化不重写（mtime 不变）。enabled=False 时移除自己的 hook。
    """
    path = Path(_claude_config_dir()) / "settings.json"
    data = _read_settings(path)
    if data is None:
        report["failed"].append(label)
        return
    original = json.dumps(data, sort_keys=True, ensure_ascii=False)
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        hooks = {}
    pre = hooks.get("PreToolUse")
    pre_list = pre if isinstance(pre, list) else []
    had_ours = False
    kept_entries: list = []
    for entry in pre_list:
        if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
            kept_entries.append(entry)
            continue
        kept_hooks = []
        removed = False
        for hook in entry["hooks"]:
            cmd = hook.get("command") if isinstance(hook, dict) else None
            if isinstance(cmd, str) and is_ours(cmd):
                had_ours = True
                removed = True
            else:
                kept_hooks.append(hook)
        if removed and not kept_hooks:
            continue
        new_entry = dict(entry)
        new_entry["hooks"] = kept_hooks
        kept_entries.append(new_entry)
    # 固定顺序：非受管 hook 保持原顺序在前，受管 Bash hook 按 rtk → 只读策略排序在后。
    # rtk 与只读两个 hook 各自幂等同步时不会互相挪动位置（settings.json mtime 稳定）。
    plain_entries: list = []
    managed_entries: list = []
    for entry in kept_entries:
        hs = entry.get("hooks") if isinstance(entry, dict) else None
        if (
            isinstance(hs, list)
            and hs
            and all(
                isinstance(h, dict)
                and isinstance(h.get("command"), str)
                and _hook_rank(h["command"]) is not None
                for h in hs
            )
        ):
            managed_entries.append(entry)
        else:
            plain_entries.append(entry)
    if enabled:
        managed_entries.append(
            {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}
        )
    managed_entries.sort(
        key=lambda e: (
            _hook_rank(e["hooks"][0]["command"])
            if isinstance(e, dict)
            and isinstance(e.get("hooks"), list)
            and e["hooks"]
            and isinstance(e["hooks"][0], dict)
            and isinstance(e["hooks"][0].get("command"), str)
            else 99
        )
    )
    kept_entries = plain_entries + managed_entries
    hooks = dict(hooks)
    if kept_entries:
        hooks["PreToolUse"] = kept_entries
    else:
        hooks.pop("PreToolUse", None)
    data = dict(data)
    if hooks:
        data["hooks"] = hooks
    else:
        data.pop("hooks", None)
    after = json.dumps(data, sort_keys=True, ensure_ascii=False)
    if after == original:
        report["skipped"].append(label)
        return
    try:
        _write_settings(path, data)
    except OSError as exc:
        log.warning("同步 %s 失败: %s", label, exc)
        report["failed"].append(label)
        return
    if enabled:
        report["updated" if had_ours else "installed"].append(label)
    else:
        report["updated"].append(label)


def _sync_rtk_hook(report: dict[str, list[str]], src: str | Path | None = None) -> None:
    """把 RTK PreToolUse hook 幂等合并进 CLAUDE_CONFIG_DIR/settings.json。

    VEGA_RTK_DISABLED=1 时移除自己的 hook；只读阶段由 VEGA_RTK_ACTIVE 在脚本内 no-op。
    """
    hook_src = Path(src or os.environ.get("VEGA_RTK_HOOK") or RTK_HOOK_SRC)
    enabled = not _env_truthy("VEGA_RTK_DISABLED")
    if enabled and not hook_src.is_file():
        return
    _sync_pre_tool_hook(
        report,
        label="rtk-hook",
        command=str(hook_src),
        enabled=enabled,
        is_ours=_is_rtk_hook_cmd,
    )


def _sync_readonly_hook(report: dict[str, list[str]], src: str | Path | None = None) -> None:
    """把只读阶段 Bash 策略 PreToolUse hook 幂等合并进 settings.json。

    与 RTK hook 各自管理自己的条目，互不覆盖；VEGA_READONLY_HOOK_DISABLED=1 时移除。
    脚本内再由 VEGA_READONLY_ACTIVE 门控，只在只读阶段运行。
    """
    hook_src = Path(src or os.environ.get("VEGA_READONLY_HOOK") or READONLY_HOOK_SRC)
    enabled = not _env_truthy("VEGA_READONLY_HOOK_DISABLED")
    if enabled and not hook_src.is_file():
        return
    _sync_pre_tool_hook(
        report,
        label="readonly-hook",
        command=str(hook_src),
        enabled=enabled,
        is_ours=_is_readonly_hook_cmd,
    )


def _context_mode_installed(config_dir: Path) -> bool:
    path = config_dir / "plugins" / "installed_plugins.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    entries = ((data.get("plugins") or {}).get(CONTEXT_MODE_PLUGIN)) or []
    if isinstance(entries, dict):
        entries = [entries]
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        install_path = entry.get("installPath")
        if install_path and (Path(install_path) / "server.mjs").is_file():
            return True
    return False


def _sync_context_mode_plugin(report: dict[str, list[str]], src: str | Path | None = None) -> None:
    """确保 context-mode 插件装进卷内 CLAUDE_CONFIG_DIR 且 enabledPlugins 为 true。

    镜像构建时已装过一份，但已有 claude-config 卷会遮住镜像目录，所以启动时按卷状态
    幂等补装/启用；VEGA_CONTEXT_MODE_DISABLED=1 时把 enabledPlugins 置 false。
    宿主机没有 /opt/claude-plugins 时仅在已安装的情况下同步开关，不调用 claude CLI。
    """
    cfg = Path(_claude_config_dir())
    settings_path = cfg / "settings.json"
    if _env_truthy("VEGA_CONTEXT_MODE_DISABLED"):
        if not settings_path.exists():
            return
        data = _read_settings(settings_path)
        if data is None:
            report["failed"].append("context-mode-plugin")
            return
        enabled_map = data.get("enabledPlugins")
        if isinstance(enabled_map, dict) and enabled_map.get(CONTEXT_MODE_PLUGIN):
            enabled_map = dict(enabled_map)
            enabled_map[CONTEXT_MODE_PLUGIN] = False
            data = dict(data)
            data["enabledPlugins"] = enabled_map
            try:
                _write_settings(settings_path, data)
            except OSError as exc:
                log.warning("关闭 context-mode 插件失败: %s", exc)
                report["failed"].append("context-mode-plugin")
                return
            report["updated"].append("context-mode-plugin")
        else:
            report["skipped"].append("context-mode-plugin")
        return
    installed = _context_mode_installed(cfg)
    source = Path(src or os.environ.get("VEGA_CLAUDE_PLUGINS_DIR") or "/opt/claude-plugins")
    has_source = (source / ".claude-plugin" / "marketplace.json").is_file()
    if not installed and not has_source:
        return
    report_status: str | None = None
    if not installed:
        env = {**os.environ, "CLAUDE_CONFIG_DIR": str(cfg)}

        def run(cmd: list[str]) -> subprocess.CompletedProcess:
            return subprocess.run(cmd, capture_output=True, text=True, env=env)

        try:
            listed = run(["claude", "plugin", "marketplace", "list"])
            out = (listed.stdout or "") + (listed.stderr or "")
            if PLUGIN_MARKETPLACE not in out:
                r = run(["claude", "plugin", "marketplace", "add", str(source)])
                if r.returncode != 0:
                    log.warning("注册本地插件市场失败: %s", (r.stderr or r.stdout).strip()[:300])
                    report["failed"].append("context-mode-plugin")
                    return
            r = run(["claude", "plugin", "install", CONTEXT_MODE_PLUGIN])
            out = ((r.stdout or "") + (r.stderr or "")).lower()
            if r.returncode != 0 and "already installed" not in out:
                log.warning("安装 context-mode 插件失败: %s", out.strip()[:300])
                report["failed"].append("context-mode-plugin")
                return
            report_status = "skipped" if "already installed" in out else "installed"
            if not _context_mode_installed(cfg):
                log.warning("context-mode 插件安装后未在卷内找到 server.mjs")
                report["failed"].append("context-mode-plugin")
                return
        except FileNotFoundError:
            log.warning("未找到 claude CLI，无法安装 context-mode 插件")
            report["failed"].append("context-mode-plugin")
            return
    data = _read_settings(settings_path)
    if data is None:
        report["failed"].append("context-mode-plugin")
        return
    enabled_map = data.get("enabledPlugins")
    if enabled_map is not None and not isinstance(enabled_map, dict):
        log.warning("settings.json enabledPlugins 不是对象，跳过启用 context-mode")
        report["failed"].append("context-mode-plugin")
        return
    settings_changed = False
    if not (isinstance(enabled_map, dict) and enabled_map.get(CONTEXT_MODE_PLUGIN) is True):
        enabled_map = dict(enabled_map or {})
        enabled_map[CONTEXT_MODE_PLUGIN] = True
        data = dict(data)
        data["enabledPlugins"] = enabled_map
        try:
            _write_settings(settings_path, data)
        except OSError as exc:
            log.warning("启用 context-mode 插件失败: %s", exc)
            report["failed"].append("context-mode-plugin")
            return
        settings_changed = True
    if report_status is None:
        report_status = "updated" if settings_changed else "skipped"
    report[report_status].append("context-mode-plugin")


def _bootstrap_plugins(report: dict[str, list[str]]) -> None:
    """LSP 插件装进 CLAUDE_CONFIG_DIR（claude CLI 幂等：重复 install rc=0 输出 already installed）。"""
    env = {**os.environ, "CLAUDE_CONFIG_DIR": _claude_config_dir()}

    def run(cmd: list[str]) -> subprocess.CompletedProcess:
        return subprocess.run(cmd, capture_output=True, text=True, env=env)

    try:
        have = run(["claude", "plugin", "list"]).stdout
        # 镜像已从本地 vega-plugins 装好：别再拉 GitHub 市场，否则同一插件会出现两份
        if all(f"{plugin}@" in have for plugin in ("typescript-lsp", "pyright-lsp", "jdtls-lsp")):
            report["skipped"].extend(["plugin-marketplace", "typescript-lsp", "pyright-lsp", "jdtls-lsp"])
            return

        r = run(["claude", "plugin", "marketplace", "list"])
        if "claude-plugins-official" in r.stdout + r.stderr:
            report["skipped"].append("plugin-marketplace")
        else:
            r = run(["claude", "plugin", "marketplace", "add", "anthropics/claude-plugins-official"])
            report["installed" if r.returncode == 0 else "failed"].append("plugin-marketplace")

        for plugin in ("typescript-lsp", "pyright-lsp", "jdtls-lsp"):
            if f"{plugin}@claude-plugins-official" in have:
                report["skipped"].append(plugin)
                continue
            r = run(["claude", "plugin", "install", f"{plugin}@claude-plugins-official"])
            out = r.stdout + r.stderr
            if r.returncode != 0 and "already installed" not in out:
                report["failed"].append(plugin)
            else:
                report["skipped" if "already installed" in out else "installed"].append(plugin)
    except FileNotFoundError:
        report["failed"].append("lsp-plugins")


def _merge_mcp_servers(config_dir: str) -> None:
    """把 CRG/serena 两个 MCP server 合并进 CLAUDE_CONFIG_DIR/.claude.json（不动其他 key）。

    用户级 MCP 的真正落点是 .claude.json 的 mcpServers：settings.json 里的同名键 claude 不读。
    """
    path = Path(config_dir) / ".claude.json"
    data: dict = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log.warning(".claude.json 解析失败，跳过 MCP 合并: %s", path)
            return
    s = get_settings()
    servers = data.setdefault("mcpServers", {})
    servers["code-review-graph"] = {
        "type": "stdio",
        "command": "code-review-graph",
        "args": ["mcp"],
        # MCP 子进程只继承 claude 的 env（VEGA_* 前缀在这里没用），嵌入配置随 entry 一起写死
        "env": {
            "CRG_OPENAI_BASE_URL": s.crg_embedding_base_url,
            "CRG_OPENAI_API_KEY": s.crg_embedding_api_key or "local",
            "CRG_OPENAI_MODEL": s.crg_embedding_model,
            "CRG_ACCEPT_CLOUD_EMBEDDINGS": "1",
        },
    }
    servers["serena"] = {
        "type": "stdio",
        "command": "serena",
        "args": ["start-mcp-server", "--context", "claude-code", "--project-from-cwd"],
        "env": {},
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _startup_sync() -> None:
    """runner 每次启动时同步持久卷里的镜像内置资产（卷不会随镜像更新）：document skills 与全局提示词。"""
    try:
        report: dict[str, list[str]] = {"installed": [], "updated": [], "skipped": [], "failed": []}
        _sync_document_skills(report)
        _sync_runner_prompt(report)
        _sync_rtk_hook(report)
        _sync_readonly_hook(report)
        _sync_context_mode_plugin(report)
        if report["installed"] or report["updated"] or report["failed"]:
            log.info("启动同步: %s", report)
    except OSError:
        log.warning("启动同步失败，claude 将缺少内置 office/pdf 技能或最新提示词", exc_info=True)


async def _worker_main() -> None:
    s = get_settings()
    if not s.runner_token:
        raise SystemExit("需要 VEGA_RUNNER_TOKEN（管理员在界面创建节点后发放）")
    name = s.runner_name or socket.gethostname()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    _startup_sync()
    # 每次启动按当前 .env 重写 MCP 条目（镜像里只装 LSP 插件与工具链，嵌入地址等随配置变）
    try:
        _merge_mcp_servers(_claude_config_dir())
    except OSError:
        log.warning("MCP 配置合并失败，claude 将没有 code-review-graph/serena", exc_info=True)
    try:
        bili.start(_claude_config_dir())
    except Exception:  # noqa: BLE001 - fail-safe：bili 起不来也要让 runner 继续跑，后续直连
        log.warning("bili 代理初始化异常，claude 将直连原上游", exc_info=True)
    runner = Runner()
    # 启动清理上一进程残留的 ft-* 预览进程（释放端口）
    try:
        preview_runner.cleanup_stale_previews()
    except Exception:  # noqa: BLE001 清理失败不阻塞启动
        log.warning("清理残留预览进程失败", exc_info=True)
    log.info("runner %s 启动，api=%s", name, s.api_url)
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()

    def _request_stop(sig: signal.Signals) -> None:
        log.info("received %s: stop claiming and drain running tasks", sig.name)
        runner.request_drain()
        stop.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, _request_stop, sig)
        except (NotImplementedError, RuntimeError):
            signal.signal(sig, lambda *_a, _sig=sig: _request_stop(_sig))
    # 一个领取循环 + 一条节点心跳 + 一条待发结果补发循环；执行不阻塞领取，并发由上游模型决定
    worker = asyncio.create_task(runner.worker_loop())
    heartbeat = asyncio.create_task(runner.heartbeat_loop())
    result_retry = asyncio.create_task(runner.result_retry_loop())
    await stop.wait()
    try:
        await asyncio.wait_for(asyncio.shield(worker), timeout=2)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        worker.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await worker
    await runner.drain(_runner_drain_seconds())
    with contextlib.suppress(Exception):
        await runner.stop_previews()
    heartbeat.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await heartbeat
    result_retry.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await result_retry
    # 退出前最后再补发一次：排空阶段刚落盘的待发结果如果在停机窗口内网络已恢复就能直接送达
    with contextlib.suppress(Exception):
        await runner.retry_pending_results()
    bili.stop()
    log.info("runner drained and stopped")


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(prog="python -m vega.runner", description="vega runner 节点")
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("bootstrap", help="安装节点工具链（幂等，可重复执行）")
    args = parser.parse_args()
    if args.cmd == "bootstrap":
        report = bootstrap()
        for key in ("installed", "updated", "skipped", "failed"):
            print(f"{key}: {', '.join(report[key]) or '（无）'}")
        return
    asyncio.run(_worker_main())


if __name__ == "__main__":
    main()
