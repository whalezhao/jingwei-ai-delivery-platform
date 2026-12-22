"""CRG 综合 MR 评审报告：把 code-review-graph 的结构化事实整理成一份可读报告。

工具取舍（对 code-review-graph 2.4.0 的 32 个 MCP 工具逐个评估后选定的组合）：

采用（单次 MR 评审真正需要的结构化事实）：
- ``detect_changes``（``--details all``）：变更文件/符号、受影响流程、测试缺口、删除符号、
  节点风险 Top、触及社区、hub、跨社区耦合、影响面摘要与图统计；
- ``get_impact_radius``：完整爆炸范围（受影响文件/符号/依赖边、未解析调用点）；
- ``get_review_context``：变更区域源码快照与文件风险（CRG 独立 venv 里调内部函数，
  app venv 通常没有 code_review_graph 包，见 ``review_context``）；
- ``query_graph``：对节点风险最高的变更符号查 ``callers_of`` / ``callees_of`` / ``tests_for``，
  补齐上下游调用链与相关测试；
- ``list_graph_stats``：图规模随 ``detect_changes`` 的 details.graph 一并返回，写入报告页脚。

不采用（及原因）：
- ``get_affected_flows`` / ``list_flows`` / ``get_flow``：``detect_changes`` 已返回本次变更
  受影响流程（实测 get_affected_flows 结果与 affected_flows 重复），全仓流程列表无变更相关性；
- ``find_large_functions``：changed_functions 自带行号，本地按行数筛变更内的大函数即可，
  全仓扫描（200+ 结果）噪音大；
- ``get_hub_nodes`` / ``get_bridge_nodes`` / ``get_knowledge_gaps`` /
  ``get_surprising_connections`` / ``get_suggested_questions`` /
  ``get_architecture_overview`` / ``list_communities`` / ``get_community``：全仓基线分析，
  与本次 MR 无关且噪音大；``detect_changes`` 的 details 已给出变更范围的
  communities / hubs / coupling / gaps；
- ``semantic_search_nodes`` / ``embed_graph`` / ``traverse_graph`` / ``get_minimal_context``：
  面向交互式 agent 探索，而 MR 评审 prompt 无工具、需要固定结构化事实；
- ``refactor`` / ``apply_refactor``：写操作，评审必须只读；
- ``generate_wiki`` / ``get_wiki_page`` / ``get_docs_section``：文档生成，与评审无关；
- ``list_repos`` / ``cross_repo_search``：跨仓检索，当前 MR 只审单仓（后续可扩展跨仓影响）；
- ``build_or_update_graph`` / ``run_postprocess``：建图是评审前置依赖，由
  ``runner._ensure_crg_graph`` 调 CLI ``build`` 完成，不进入报告数据。

报告里的风险评分与「CRG 自动发现」全部由本模块基于结构化事实确定性计算，模型不可改分；
模型只负责给出 approve/modify 结论与真实缺陷 issues。
"""
from __future__ import annotations

import json
import logging
import shutil
import subprocess
from collections import Counter
from pathlib import Path

log = logging.getLogger("vega.crg_review")

SEVERITY_ORDER = {"high": 0, "mid": 1, "low": 2}
SEVERITY_CN = {"high": "高", "mid": "中", "low": "低"}
# 与 code_review_graph.constants.SECURITY_KEYWORDS 保持一致；独立复制避免强依赖其包路径
SECURITY_KEYWORDS = frozenset(
    {
        "auth", "login", "password", "token", "session", "crypt", "secret",
        "credential", "permission", "sql", "query", "execute", "connect",
        "socket", "request", "http", "sanitize", "validate", "encrypt",
        "decrypt", "hash", "sign", "verify", "admin", "privilege",
    }
)
LARGE_FUNC_LINES = 60
TOP_QUERY_SYMBOLS = 3
CONTEXT_CAP = 120_000
_QUERY_LIMIT = 8


def _run_json(cmd: list[str], timeout: int = 180) -> dict | None:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0 or not (r.stdout or "").strip():
        return None
    try:
        data = json.loads(r.stdout)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _git_out(repo: str, *args: str) -> str:
    try:
        r = subprocess.run(
            ["git", "-C", repo, *args], capture_output=True, text=True, timeout=60
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout if r.returncode == 0 else ""


def _rel(path: str | None, roots: list[str]) -> str:
    if not path:
        return ""
    p = str(path)
    for r in roots:
        r = r.rstrip("/")
        if p == r:
            return "."
        if p.startswith(r + "/"):
            return p[len(r) + 1 :]
    return p


def _sym_name(qn: str | None) -> str:
    """绝对 qualified_name → 可读符号名（去掉 path:: 前缀）。"""
    if not qn:
        return "?"
    return str(qn).rsplit("::", 1)[-1]


def _is_test_path(path: str | None) -> bool:
    p = (path or "").replace("\\", "/").lower()
    if "/test/" in p or "/tests/" in p or p.startswith(("test/", "tests/")):
        return True
    if "/__tests__/" in p or "/src/test/" in p:
        return True
    name = p.rsplit("/", 1)[-1]
    return (
        name.endswith(("test.java", "_test.go", "_test.py"))
        or name.startswith("test_")
        or ".test." in name
        or ".spec." in name
    )


def _context_python() -> str | None:
    """code-review-graph 是 uv tool 独立装的：从 CLI shebang 找它自己的解释器。"""
    exe = shutil.which("code-review-graph")
    if not exe:
        return None
    try:
        first = Path(exe).read_text(encoding="utf-8", errors="ignore").splitlines()[0]
    except (OSError, IndexError):
        return None
    if not first.startswith("#!"):
        return None
    parts = first[2:].strip().split()
    return parts[0] if parts and Path(parts[0]).exists() else None


def _format_review_context(ctx: dict) -> str:
    parts: list[str] = []
    if ctx.get("summary"):
        parts.append(f"- **CRG 摘要**：{ctx['summary']}")
    if ctx.get("risk") is not None:
        parts.append(f"- **CRG 风险值**：{ctx['risk']}")
    c = ctx.get("context") or {}
    file_risk = c.get("file_risk") or {}
    if isinstance(file_risk, dict) and file_risk:
        ranked = sorted(file_risk.items(), key=lambda kv: (-float(kv[1] or 0), kv[0]))[:8]
        parts.append("- **文件风险**：" + "、".join(f"`{p}` {v}" for p, v in ranked))
    guidance = c.get("review_guidance")
    if guidance:
        if isinstance(guidance, (list, tuple)):
            guidance = "\n".join(f"  - {g}" for g in guidance)
        parts.append(f"- **评审提示**：\n{str(guidance).strip()}")
    snippets = c.get("source_snippets") or {}
    if isinstance(snippets, dict) and snippets:
        parts.append("\n### 变更区域源码快照")
        for path in sorted(snippets):
            code = str(snippets[path] or "").rstrip()
            if not code:
                continue
            parts.append(f"\n#### `{path}`\n```\n{code}\n```")
        regions = c.get("source_regions") or {}
        if c.get("source_truncated"):
            parts.append(
                f"\n…（源码快照被 CRG 截断：显示 {regions.get('shown', '?')}/"
                f"{regions.get('total', '?')} 个区域）"
            )
    return "\n".join(parts).strip()


def review_context(repo: Path, base: str, files: list[str]) -> tuple[str, str]:
    """变更区域源码，返回（标题, 正文）：优先 CRG get_review_context，失败退回 git diff。"""
    py = _context_python()
    if py:
        script = (
            "import json,sys;"
            "from code_review_graph.tools.review import get_review_context;"
            "print(json.dumps(get_review_context(changed_files=json.loads(sys.argv[3]), "
            "base=sys.argv[2], repo_root=sys.argv[1], max_files=8, max_lines_per_file=80, "
            "max_results=20), ensure_ascii=False, default=str))"
        )
        try:
            r = subprocess.run(
                [py, "-c", script, str(repo), base, json.dumps(files[:50])],
                capture_output=True,
                text=True,
                timeout=120,
            )
            if r.returncode == 0 and (r.stdout or "").strip():
                body = _format_review_context(json.loads(r.stdout))
                if body:
                    return "CRG review-context", body
        except (OSError, ValueError, subprocess.TimeoutExpired):
            log.debug("crg review-context 失败，退回 git diff", exc_info=True)
    diff = _git_out(str(repo), "diff", "--unified=3", f"{base}...HEAD", "--", *files[:50])
    return ("git diff", diff) if diff else ("", "")


def _top_risk_symbols(detect: dict, limit: int = TOP_QUERY_SYMBOLS) -> list[dict]:
    roots: list[str] = []
    risk_nodes = ((detect.get("details") or {}).get("risk")) or []
    picks: list[dict] = []
    seen: set[str] = set()
    for n in risk_nodes:
        qn = n.get("qualified_name") or ""
        if not qn or qn in seen or _is_test_path(n.get("file_path")):
            continue
        seen.add(qn)
        picks.append(n)
        if len(picks) >= limit:
            return picks
    # details.risk 缺失时退回 changed_functions 里非测试节点
    for n in detect.get("changed_functions") or []:
        qn = n.get("qualified_name") or ""
        if n.get("is_test") or _is_test_path(n.get("file_path")) or qn in seen:
            continue
        if n.get("kind") not in ("Function", "Class"):
            continue
        seen.add(qn)
        picks.append(n)
        if len(picks) >= limit:
            break
    _ = roots
    return picks


def _condense_query(data: dict | None, roots: list[str]) -> dict | None:
    if not isinstance(data, dict):
        return None
    results = data.get("results") or []
    return {
        "count": data.get("result_count", len(results)),
        "items": [
            {
                "qualified_name": r.get("qualified_name") or r.get("name"),
                "file_path": _rel(r.get("file_path"), roots),
                "line_start": r.get("line_start"),
            }
            for r in results[:_QUERY_LIMIT]
            if isinstance(r, dict)
        ],
    }


def collect(
    repo: Path,
    base: str,
    files: list[str],
    *,
    graph_repo: Path | None = None,
    context_provider=None,
) -> dict:
    """跑 CRG 组合工具并返回结构化分析结果（不拼原始 JSON，供报告/证据复用）。"""
    repo = Path(repo)
    graph = Path(graph_repo) if graph_repo else repo
    files = [str(f) for f in (files or []) if f]
    roots = [str(repo), str(graph)]

    detect = _run_json(
        [
            "code-review-graph", "detect-changes",
            "--base", base, "--repo", str(repo), "--details", "all",
        ]
    )
    impact = (
        _run_json(
            [
                "code-review-graph", "impact",
                "--files", *files[:50], "--base", base, "--repo", str(graph),
            ]
        )
        if files
        else None
    )

    queries: list[dict] = []
    if detect:
        for sym in _top_risk_symbols(detect):
            target = sym.get("qualified_name") or ""
            if not target:
                continue
            queries.append(
                {
                    "symbol": target,
                    "callers": _condense_query(
                        _run_json(
                            ["code-review-graph", "query", "callers_of", target, "--repo", str(repo)],
                            timeout=60,
                        ),
                        roots,
                    ),
                    "callees": _condense_query(
                        _run_json(
                            ["code-review-graph", "query", "callees_of", target, "--repo", str(repo)],
                            timeout=60,
                        ),
                        roots,
                    ),
                    "tests": _condense_query(
                        _run_json(
                            ["code-review-graph", "query", "tests_for", target, "--repo", str(repo)],
                            timeout=60,
                        ),
                        roots,
                    ),
                }
            )

    if context_provider is None:
        context_provider = review_context
    try:
        label, ctx = context_provider(repo, base, files)
    except Exception:  # noqa: BLE001 — 上下文缺失不拖垮评审
        log.warning("crg context provider 失败 %s", repo, exc_info=True)
        label, ctx = "", ""

    return {
        "repo": str(repo),
        "graph_repo": str(graph),
        "base": base,
        "files": files,
        "roots": roots,
        "detect": detect,
        "impact": impact,
        "queries": queries,
        "context_label": label or "",
        "context_text": ctx or "",
    }


def _crg_available(a: dict) -> bool:
    return bool(a.get("detect") or a.get("impact"))


def _changed_code_nodes(a: dict) -> list[dict]:
    d = a.get("detect") or {}
    roots = a.get("roots") or []
    out: list[dict] = []
    for n in d.get("changed_functions") or []:
        if n.get("is_test") or _is_test_path(_rel(n.get("file_path"), roots)):
            continue
        if n.get("kind") not in ("Function", "Class"):
            continue
        out.append(n)
    return out


def _changed_test_nodes(a: dict) -> list[dict]:
    d = a.get("detect") or {}
    roots = a.get("roots") or []
    return [
        n
        for n in (d.get("changed_functions") or [])
        if n.get("is_test") or _is_test_path(_rel(n.get("file_path"), roots))
    ]


def _config_files(a: dict) -> tuple[list[str], list[str], list[str]]:
    d = a.get("detect") or {}
    roots = a.get("roots") or []
    yaml_files = sorted(
        {_rel(x.get("file_path"), roots) for x in (d.get("changed_yaml_paths") or []) if isinstance(x, dict)}
    )
    json_files = sorted(
        {_rel(x.get("file_path"), roots) for x in (d.get("changed_json_paths") or []) if isinstance(x, dict)}
    )

    indexed = {_rel(n.get("file_path"), roots) for n in (d.get("changed_functions") or [])}
    indexed.update(yaml_files)
    indexed.update(json_files)
    impact = a.get("impact") or {}
    unmatched: list[str] = []
    seen: set[str] = set()
    for f in impact.get("unmatched_files") or []:
        rel = _rel(f, roots) if isinstance(f, str) else ""
        if rel and rel not in seen:
            seen.add(rel)
            unmatched.append(rel)
    for f in a.get("files") or []:
        if f not in indexed and f not in seen:
            seen.add(f)
            unmatched.append(f)
    return yaml_files, json_files, unmatched


def _security_hits(a: dict) -> list[dict]:
    roots = a.get("roots") or []
    hits: list[dict] = []
    for n in _changed_code_nodes(a):
        name = str(n.get("name") or "")
        low = name.lower()
        matched = next((k for k in sorted(SECURITY_KEYWORDS) if k in low), None)
        if not matched:
            continue
        hits.append(
            {
                "qualified_name": n.get("qualified_name") or name,
                "name": name,
                "file": _rel(n.get("file_path"), roots),
                "line": n.get("line_start") or 0,
                "keyword": matched,
                "risk_score": float(n.get("risk_score") or 0),
            }
        )
    hits.sort(key=lambda h: (-h["risk_score"], h["qualified_name"]))
    return hits


def _large_funcs(a: dict) -> list[dict]:
    out = []
    for n in _changed_code_nodes(a):
        if n.get("kind") != "Function":
            continue
        span = (n.get("line_end") or 0) - (n.get("line_start") or 0) + 1
        if span >= LARGE_FUNC_LINES:
            out.append({**_span_node(a, n), "span": span})
    out.sort(key=lambda n: (-n["span"], n["qualified_name"]))
    return out


def _span_node(a: dict, n: dict) -> dict:
    roots = a.get("roots") or []
    return {
        "qualified_name": n.get("qualified_name") or n.get("name") or "?",
        "name": n.get("name") or "?",
        "file": _rel(n.get("file_path"), roots),
        "line": n.get("line_start") or 0,
    }


def _risk(a: dict) -> dict:
    """确定性风险评分（0-100）：只依赖 CRG 结构化事实，公式见报告第三节。"""
    d = a.get("detect") or {}
    details = d.get("details") or {}
    imp = a.get("impact") or {}
    det_imp = details.get("impact") or {}

    impacted_files = len(imp.get("impacted_files") or []) or int(det_imp.get("impacted_files") or 0)
    impacted_nodes = (
        int(imp.get("total_impacted") or 0)
        or len(imp.get("impacted_nodes") or [])
        or int(det_imp.get("impacted_nodes") or 0)
    )
    unresolved = int(imp.get("unresolved_call_sites") or 0)
    impact_score = round(
        10 * min(1.0, impacted_files / 30)
        + 10 * min(1.0, impacted_nodes / 60)
        + 5 * min(1.0, unresolved / 100),
        1,
    )

    code_nodes = _changed_code_nodes(a)
    uncovered = d.get("test_gaps_uncovered")
    if uncovered is None:
        uncovered = sum(1 for g in (d.get("test_gaps") or []) if g.get("coverage") == "none")
    uncovered = int(uncovered or 0)
    tests_score = round(20 * min(1.0, uncovered / max(5, len(code_nodes))), 1)

    sec_hits = _security_hits(a)
    security_score = round(15 * min(1.0, len(sec_hits) / 5), 1)

    flows = d.get("affected_flows") or []
    max_crit = max((float(f.get("criticality") or 0) for f in flows), default=0.0)
    coupling = details.get("coupling") or {}
    cross = int(coupling.get("cross_community") or 0)
    touched = (details.get("communities") or {}).get("touched") or []
    flow_score = round(
        4 * min(1.0, len(flows) / 10)
        + 4 * min(1.0, max_crit)
        + 4 * min(1.0, cross / 5)
        + 3 * min(1.0, len(touched) / 4),
        1,
    )

    large = _large_funcs(a)
    scale_score = round(
        4 * min(1.0, len(a.get("files") or []) / 20)
        + 4 * min(1.0, len(code_nodes) / 30)
        + 2 * min(1.0, len(large) / 3),
        1,
    )

    risk_nodes = details.get("risk") or []
    top_node = max(
        (r for r in risk_nodes if isinstance(r, dict)),
        key=lambda r: float(r.get("risk_score") or 0),
        default=None,
    )
    top_risk = float(top_node.get("risk_score") or 0) if top_node else 0.0
    crg_score = round(15 * min(1.0, top_risk), 1)

    rows = [
        {
            "name": "爆炸范围",
            "weight": 25,
            "detail": f"受影响文件 {impacted_files}、受影响符号 {impacted_nodes}、未解析调用点 {unresolved}",
            "score": impact_score,
        },
        {
            "name": "测试覆盖",
            "weight": 20,
            "detail": f"未覆盖变更符号 {uncovered} / 变更代码符号 {len(code_nodes)}",
            "score": tests_score,
        },
        {
            "name": "安全敏感",
            "weight": 15,
            "detail": f"命中安全关键词的变更符号 {len(sec_hits)} / 阈值 5",
            "score": security_score,
        },
        {
            "name": "流程与耦合",
            "weight": 15,
            "detail": f"受影响流程 {len(flows)}（最高关键度 {max_crit:.2f}）、跨社区调用 {cross}、触及社区 {len(touched)}",
            "score": flow_score,
        },
        {
            "name": "变更规模",
            "weight": 10,
            "detail": f"变更文件 {len(a.get('files') or [])}、变更代码符号 {len(code_nodes)}、大函数（≥{LARGE_FUNC_LINES} 行）{len(large)}",
            "score": scale_score,
        },
        {
            "name": "CRG 节点风险",
            "weight": 15,
            "detail": (
                f"最高节点风险 {top_risk:.2f}（{_sym_name(top_node.get('qualified_name'))}）"
                if top_node
                else "无节点风险数据"
            ),
            "score": crg_score,
        },
    ]
    score = round(sum(r["score"] for r in rows), 1)
    level = "高" if score >= 70 else "中" if score >= 40 else "低"
    return {
        "score": score,
        "level": level,
        "rows": rows,
        "top_node": top_node,
        "top_risk": top_risk,
        "impacted_files": impacted_files,
        "impacted_nodes": impacted_nodes,
        "unresolved": unresolved,
        "cross": cross,
        "touched": touched,
        "max_crit": max_crit,
        "flows": flows,
    }


def _findings(a: dict) -> list[dict]:
    """确定性自动发现（按严重程度排序），与模型 issues 合并进报告第四节。"""
    d = a.get("detect") or {}
    details = d.get("details") or {}
    roots = a.get("roots") or []
    out: list[dict] = []

    # 1. 测试缺口
    gaps = d.get("test_gaps") or []
    uncovered = [g for g in gaps if g.get("coverage") == "none"]
    indirect = [g for g in gaps if g.get("coverage") == "indirect"]
    hotspots = (details.get("gaps") or {}).get("hotspots") or []
    uncovered_n = int(d.get("test_gaps_uncovered") or len(uncovered))
    if uncovered_n or hotspots:
        hot = sorted(
            [h for h in hotspots if isinstance(h, dict) and ((h.get("callers") or 0) > 0 or (h.get("flows") or 0) > 0)],
            key=lambda h: (-(h.get("callers") or 0), -(h.get("flows") or 0), h.get("qualified_name") or ""),
        )
        sev = "high" if hot else "mid"
        first = (hot or hotspots or uncovered or [{}])[0]
        file = _rel(first.get("file_path") or first.get("file"), roots)
        line = first.get("line_start") or 0
        if hot:
            listed = "；".join(
                f"`{_sym_name(h.get('qualified_name'))}`（调用方 {h.get('callers', 0)}、流程 {h.get('flows', 0)}，"
                f"`{_rel(h.get('file_path'), roots)}:{h.get('line_start', '?')}`）"
                for h in hot[:5]
            )
            note = f"无直接测试覆盖且位于调用/流程热点：{listed}。"
        else:
            listed = "；".join(
                f"`{g.get('name')}`（`{_rel(g.get('file') or g.get('file_path'), roots)}:{g.get('line_start', '?')}`）"
                for g in uncovered[:5]
            )
            note = f"无直接测试覆盖的变更符号：{listed}。" if listed else ""
        note += f"共 {uncovered_n} 个变更符号缺少直接测试覆盖"
        if len(_changed_code_nodes(a)) and uncovered_n:
            note += f"（变更代码符号 {len(_changed_code_nodes(a))} 个）"
        if indirect:
            note += f"，另有 {len(indirect)} 个仅间接覆盖"
        note += "；建议补充单元/集成测试覆盖关键路径。"
        out.append(
            {
                "severity": sev,
                "title": f"变更符号缺少测试覆盖（{uncovered_n} 个）",
                "file": file,
                "line": line,
                "note": note,
                "source": "CRG 图分析",
            }
        )

    # 2. 安全敏感变更
    hits = _security_hits(a)
    if hits:
        sev = "high" if len(hits) >= 3 else "mid"
        listed = "；".join(
            f"`{_sym_name(h['qualified_name'])}`（关键词 `{h['keyword']}`，`{h['file']}:{h['line']}`）"
            for h in hits[:6]
        )
        extra = f" 等 {len(hits)} 处" if len(hits) > 6 else ""
        out.append(
            {
                "severity": sev,
                "title": f"变更涉及安全敏感代码（{len(hits)} 处）",
                "file": hits[0]["file"],
                "line": hits[0]["line"],
                "note": f"命中安全关键词：{listed}{extra}。建议重点核查鉴权、输入校验、边界条件与异常路径。",
                "source": "CRG 图分析",
            }
        )

    # 3. 大函数
    large = _large_funcs(a)
    if large:
        listed = "；".join(
            f"`{_sym_name(n['qualified_name'])}`（{n['span']} 行，`{n['file']}:{n['line']}`）"
            for n in large[:5]
        )
        out.append(
            {
                "severity": "mid",
                "title": f"变更包含大函数（{len(large)} 个，≥{LARGE_FUNC_LINES} 行）",
                "file": large[0]["file"],
                "line": large[0]["line"],
                "note": f"{listed}。大函数分支多、难以完整覆盖，建议确认新增逻辑已覆盖并考虑拆分。",
                "source": "CRG 图分析",
            }
        )

    # 4. 跨社区耦合
    coupling = details.get("coupling") or {}
    cross = int(coupling.get("cross_community") or 0)
    cross_lang = int(coupling.get("cross_language") or 0)
    edges = [e for e in (coupling.get("edges") or []) if isinstance(e, dict)]
    if cross or cross_lang:
        listed = "；".join(
            f"`{_sym_name(e.get('source'))}`（{e.get('source_community')}）→ `{_sym_name(e.get('target'))}`"
            f"（{e.get('target_community')}，{','.join(e.get('reasons') or []) or 'cross-community'}）"
            for e in edges[:5]
        )
        note = f"跨社区调用：{listed}。" if listed else ""
        note += f"共 {cross} 条跨社区边" + (f"、{cross_lang} 条跨语言边" if cross_lang else "")
        note += "，改动可能影响多个模块的约定/契约，建议确认跨模块调用方。"
        out.append(
            {
                "severity": "mid",
                "title": f"变更涉及跨社区/跨模块耦合（{cross} 条）",
                "file": "",
                "line": 0,
                "note": note,
                "source": "CRG 图分析",
            }
        )

    # 5. 受影响流程
    flows = [f for f in (d.get("affected_flows") or []) if isinstance(f, dict)]
    if flows:
        flows_sorted = sorted(
            flows, key=lambda f: (-(f.get("criticality") or 0), f.get("name") or "")
        )
        max_crit = float(flows_sorted[0].get("criticality") or 0)
        sev = "high" if max_crit >= 0.7 else "mid" if max_crit >= 0.4 else "low"
        listed = "；".join(
            f"`{f.get('name')}`（关键度 {float(f.get('criticality') or 0):.2f}，深度 {f.get('depth')}，"
            f"{f.get('node_count')} 节点/{f.get('file_count')} 文件）"
            for f in flows_sorted[:5]
        )
        out.append(
            {
                "severity": sev,
                "title": f"影响执行流程（{len(flows)} 条）",
                "file": "",
                "line": 0,
                "note": f"受影响流程 Top：{listed}。建议对这些流程做端到端回归（调用链见第二节）。",
                "source": "CRG 图分析",
            }
        )

    # 6. 删除符号
    removed = [r for r in (d.get("removed_symbols") or []) if isinstance(r, dict)]
    if removed:
        with_users = [r for r in removed if (r.get("users") or 0) > 0]
        sev = "high" if with_users else "mid"
        listed = "；".join(
            f"`{_sym_name(r.get('qualified_name') or r.get('name'))}`（残留引用 {r.get('users', 0)}）"
            for r in removed[:5]
        )
        out.append(
            {
                "severity": sev,
                "title": f"删除符号（{len(removed)} 个）",
                "file": _rel(removed[0].get("file_path"), roots),
                "line": removed[0].get("line_start") or 0,
                "note": f"{listed}。删除符号需确认仓库外调用方与兼容性影响。",
                "source": "CRG 图分析",
            }
        )

    # 7. 高中心度符号
    hubs = [h for h in ((details.get("hubs") or {}).get("nodes") or []) if isinstance(h, dict)]
    if hubs:
        listed = "；".join(
            f"`{_sym_name(h.get('qualified_name'))}`（度 {h.get('degree')}，排名 {h.get('rank')}，"
            f"`{_rel(h.get('file_path'), roots)}:{h.get('line_start')}`）"
            for h in hubs[:3]
        )
        out.append(
            {
                "severity": "low",
                "title": f"变更触及高中心度符号（{len(hubs)} 个）",
                "file": _rel(hubs[0].get("file_path"), roots),
                "line": hubs[0].get("line_start") or 0,
                "note": f"{listed}。这些节点被较多调用/引用，修改后需回归全部调用方。",
                "source": "CRG 图分析",
            }
        )

    # 8. 图分析覆盖缺口
    imp = a.get("impact") or {}
    unmatched = imp.get("unmatched_files") or []
    unresolved = imp.get("unresolved_call_sites") or 0
    if unmatched or unresolved:
        bits = []
        if unmatched:
            bits.append(f"{len(unmatched)} 个变更文件未进入调用图（{', '.join(str(x) for x in unmatched[:5])}）")
        if unresolved:
            bits.append(f"{unresolved} 处调用点未能解析")
        out.append(
            {
                "severity": "low",
                "title": "图分析存在覆盖缺口",
                "file": "",
                "line": 0,
                "note": "；".join(bits) + "。爆炸范围可能被低估，未索引文件（配置/XML/未识别语言等）建议人工确认。",
                "source": "CRG 图分析",
            }
        )

    order = {id(f): i for i, f in enumerate(out)}
    out.sort(key=lambda f: (SEVERITY_ORDER.get(f["severity"], 1), order[id(f)]))
    return out


def normalize_issues(issues) -> list[dict]:
    """把模型给出的 issues 规范成 {file,line,severity,note} 并按严重程度排序（存库/评论兼容）。"""
    out: list[dict] = []
    mapping = {
        "critical": "high", "high": "high", "p0": "high",
        "medium": "mid", "mid": "mid", "moderate": "mid",
        "low": "low", "info": "low", "minor": "low",
    }
    for item in issues or []:
        if not isinstance(item, dict):
            continue
        sev = mapping.get(str(item.get("severity") or "mid").strip().lower(), "mid")
        try:
            line = int(item.get("line") or 0)
        except (TypeError, ValueError):
            line = 0
        out.append(
            {
                "file": str(item.get("file") or ""),
                "line": line,
                "severity": sev,
                "note": str(item.get("note") or "").strip(),
            }
        )
    out.sort(key=lambda x: SEVERITY_ORDER.get(x["severity"], 1))
    return out


def _section_summary(a: dict) -> str:
    d = a.get("detect") or {}
    roots = a.get("roots") or []
    yaml_files, json_files, unmatched = _config_files(a)
    files = a.get("files") or []
    lines = ["## 一、变更摘要", ""]
    if not d:
        lines.append(
            "- CRG 图分析不可用，无法给出符号级摘要；改动文件："
            + ("、".join(f"`{f}`" for f in files[:20]) or "（无）")
        )
        return "\n".join(lines)
    cf = d.get("changed_functions") or []
    code_nodes = _changed_code_nodes(a)
    test_nodes = _changed_test_nodes(a)
    lines.append(
        f"- **改动文件**：{len(files)} 个；**变更符号**：{len(cf)} 个"
        f"（代码 {len(code_nodes)}、测试 {len(test_nodes)}）；"
        f"**配置路径**：YAML {len(yaml_files)} 个、JSON {len(json_files)} 个"
    )
    by_file: dict[str, list[dict]] = {}
    for n in cf:
        rel = _rel(n.get("file_path"), roots)
        if rel:
            by_file.setdefault(rel, []).append(n)
    ranked = sorted(
        by_file.items(),
        key=lambda kv: (
            -max(float(x.get("risk_score") or 0) for x in kv[1]),
            -len(kv[1]),
            kv[0],
        ),
    )
    if ranked:
        lines.append("")
        lines.append("| 文件 | 变更符号（行号） | 最高节点风险 |")
        lines.append("|---|---|---|")
        for rel, nodes in ranked[:15]:
            nodes_sorted = sorted(
                nodes,
                key=lambda x: (-float(x.get("risk_score") or 0), x.get("line_start") or 0),
            )
            syms = "、".join(f"`{n.get('name')}` (L{n.get('line_start')})" for n in nodes_sorted[:6])
            if len(nodes_sorted) > 6:
                syms += f" 等 {len(nodes_sorted)} 个"
            mx = max(float(x.get("risk_score") or 0) for x in nodes)
            lines.append(f"| `{rel}` | {syms} | {mx:.2f} |")
        if len(ranked) > 15:
            lines.append(f"\n…其余 {len(ranked) - 15} 个文件未列出（见爆炸范围）。")
    config_bits: list[str] = []
    if yaml_files:
        cfg = "、".join(f"`{p}`" for p in yaml_files[:5])
        config_bits.append(f"YAML 配置：{cfg}" + (f" 等 {len(yaml_files)} 个" if len(yaml_files) > 5 else ""))
    if json_files:
        cfg = "、".join(f"`{p}`" for p in json_files[:5])
        config_bits.append(f"JSON 配置：{cfg}" + (f" 等 {len(json_files)} 个" if len(json_files) > 5 else ""))
    if unmatched:
        config_bits.append("未索引：" + "、".join(f"`{p}`" for p in unmatched[:8]))
    if config_bits:
        lines.append(f"- **配置/未索引文件**：{'；'.join(config_bits)}")
    return "\n".join(lines)


def _query_fmt(q: dict | None) -> tuple[str, list[dict]]:
    if not q or not q.get("items"):
        return "无", []
    items = q["items"]
    shown = "、".join(f"`{_sym_name(i.get('qualified_name'))}`" for i in items[:5])
    count = int(q.get("count") or len(items))
    if count > 5:
        shown += f" 等 {count} 个"
    return shown, items


def _section_blast(a: dict) -> str:
    d = a.get("detect") or {}
    details = d.get("details") or {}
    imp = a.get("impact") or {}
    det_imp = details.get("impact") or {}
    roots = a.get("roots") or []
    lines = ["## 二、爆炸范围（Blast Radius）", ""]
    if not _crg_available(a):
        lines.append("- CRG 图分析不可用，无法计算爆炸范围；仅提供变更区域源码供评审模型判断。")
        return "\n".join(lines)

    impacted_files = len(imp.get("impacted_files") or []) or int(det_imp.get("impacted_files") or 0)
    impacted_nodes = (
        int(imp.get("total_impacted") or 0)
        or len(imp.get("impacted_nodes") or [])
        or int(det_imp.get("impacted_nodes") or 0)
    )
    unresolved = int(imp.get("unresolved_call_sites") or 0)
    touched = (details.get("communities") or {}).get("touched") or []
    coupling = details.get("coupling") or {}
    cross = int(coupling.get("cross_community") or 0)
    cross_lang = int(coupling.get("cross_language") or 0)
    edges = imp.get("edges") or []
    edge_counts = Counter(str(e.get("kind") or "?") for e in edges if isinstance(e, dict))

    lines.append("### 2.1 影响面总览")
    lines.append(f"- **受影响文件**：{impacted_files} 个（含直接/间接依赖）；**受影响符号**：{impacted_nodes} 个")
    if imp:
        edges_total = len(edges) + int(imp.get("edges_omitted") or 0)
        edge_txt = "、".join(f"{k} {v}" for k, v in edge_counts.most_common(5)) or "无"
        lines.append(f"- **依赖边**：{edge_txt}（共 {edges_total} 条）")
    lines.append(
        f"- **未解析调用点**：{unresolved} 处"
        + ("（调用关系解析缺口，实际影响面可能更大）" if unresolved else "")
    )
    if touched:
        comm = "、".join(
            f"`{c.get('name')}`（{c.get('changed')}/{c.get('size')} 变更）"
            for c in sorted(touched, key=lambda x: -(x.get("changed") or 0))
        )
        lines.append(f"- **触及社区**：{comm}；**跨社区调用**：{cross} 条" + (f"、跨语言 {cross_lang} 条" if cross_lang else ""))
    top_files = [t for t in (det_imp.get("top_files") or []) if isinstance(t, dict)]
    if top_files:
        listed = "、".join(f"`{_rel(t.get('file_path'), roots)}`（{t.get('nodes')} 符号）" for t in top_files[:10])
        lines.append(f"- **受影响文件 Top**：{listed}")

    # 2.2 调用链上下游
    callers = [c for c in (det_imp.get("callers") or []) if isinstance(c, dict)]
    queries = a.get("queries") or []
    test_items: list[dict] = []
    lines.append("")
    lines.append("### 2.2 调用链上下游")
    if callers:
        lines.append("**上游调用方（CRG impact / callers）**：")
        for c in callers[:6]:
            names = "、".join(f"`{_sym_name(x)}`" for x in (c.get("callers") or [])[:4])
            total = int(c.get("total") or len(c.get("callers") or []))
            more = f" 等 {total} 个" if total > len((c.get("callers") or [])[:4]) else ""
            lines.append(
                f"- `{_sym_name(c.get('qualified_name'))}`（`{_rel(c.get('file_path'), roots)}:{c.get('line_start')}`）"
                f" ← {names}{more}"
            )
    if queries:
        lines.append("**重点符号调用链（CRG query_graph：callers_of / callees_of / tests_for）**：")
        for q in queries:
            callers_txt, _ = _query_fmt(q.get("callers"))
            callees_txt, _ = _query_fmt(q.get("callees"))
            tests_txt, found = _query_fmt(q.get("tests"))
            test_items.extend(found)
            lines.append(
                f"- `{_sym_name(q.get('symbol'))}`：调用方 {callers_txt}；下游 {callees_txt}；相关测试 {tests_txt}"
            )
    if not callers and not queries:
        lines.append("- 无可用调用链数据（CRG impact / query 未返回）。")

    # 2.3 受影响流程
    flows = [f for f in (d.get("affected_flows") or []) if isinstance(f, dict)]
    lines.append("")
    lines.append("### 2.3 受影响执行流程")
    if flows:
        flows_sorted = sorted(flows, key=lambda f: (-(f.get("criticality") or 0), f.get("name") or ""))
        for f in flows_sorted[:8]:
            steps = [s for s in (f.get("steps") or []) if isinstance(s, dict)]
            chain = " → ".join(str(s.get("name") or "?") for s in steps[:6])
            if len(steps) > 6:
                chain += " → …"
            lines.append(
                f"- `{f.get('name')}`（关键度 {float(f.get('criticality') or 0):.2f}，深度 {f.get('depth')}，"
                f"{f.get('node_count')} 节点/{f.get('file_count')} 文件）" + (f"：{chain}" if chain else "")
            )
        if len(flows_sorted) > 8:
            lines.append(f"- …其余 {len(flows_sorted) - 8} 条流程")
    else:
        lines.append("- 未影响已识别的执行流程。")

    # 2.4 相关测试
    test_files = sorted(
        {
            _rel(n.get("file_path"), roots)
            for n in _changed_test_nodes(a)
            if _rel(n.get("file_path"), roots)
        }
    )
    gaps = [g for g in (d.get("test_gaps") or []) if isinstance(g, dict)]
    uncovered = [g for g in gaps if g.get("coverage") == "none"]
    indirect = [g for g in gaps if g.get("coverage") == "indirect"]
    hotspots = [h for h in ((details.get("gaps") or {}).get("hotspots") or []) if isinstance(h, dict)]
    uncovered_n = int(d.get("test_gaps_uncovered") or len(uncovered))
    lines.append("")
    lines.append("### 2.4 相关测试与覆盖缺口")
    if test_files:
        lines.append("- **本次改动的测试文件**：" + "、".join(f"`{p}`" for p in test_files[:10]))
    else:
        lines.append("- **本次改动未包含测试文件**")
    if uncovered_n:
        names = "、".join(f"`{g.get('name')}`" for g in uncovered[:10])
        lines.append(
            f"- **无直接测试覆盖的变更符号**：{uncovered_n} 个"
            + (f"（{names}" + (" 等" if uncovered_n > 10 else "") + "）" if names else "")
        )
    if hotspots:
        hot = "；".join(
            f"`{_sym_name(h.get('qualified_name'))}`（调用方 {h.get('callers', 0)}、流程 {h.get('flows', 0)}）"
            for h in hotspots[:6]
        )
        lines.append(f"- **未覆盖且位于调用/流程热点**：{hot}")
    if indirect:
        lines.append(f"- **仅间接覆盖的变更符号**：{len(indirect)} 个")
    if test_items:
        related = "；".join(
            f"`{_sym_name(i.get('qualified_name'))}`（`{i.get('file_path')}:{i.get('line_start')}`）"
            for i in test_items[:6]
        )
        lines.append(f"- **CRG 关联测试（tests_for）**：{related}")

    # 2.5 回归面
    lines.append("")
    lines.append("### 2.5 潜在回归面")
    crit_high = sum(1 for f in flows if float(f.get("criticality") or 0) >= 0.7)
    bits = []
    if flows:
        bits.append(f"受影响流程 {len(flows)} 条（关键度≥0.70 的 {crit_high} 条）")
    if cross:
        bits.append(f"跨社区调用 {cross} 条")
    if touched:
        bits.append(f"触及社区 {len(touched)} 个")
    removed = [r for r in (d.get("removed_symbols") or []) if isinstance(r, dict)]
    if removed:
        bits.append(f"删除符号 {len(removed)} 个")
    if unresolved:
        bits.append(f"未解析调用点 {unresolved} 处")
    _, _, unmatched = _config_files(a)
    if unmatched:
        bits.append(f"未索引变更文件 {len(unmatched)} 个")
    lines.append("- **回归重点**：" + ("；".join(bits) if bits else "无明显额外回归面") + "。")
    coupling_edges = [e for e in (coupling.get("edges") or []) if isinstance(e, dict)]
    if coupling_edges:
        lines.append(
            "- **跨社区依赖边**："
            + "；".join(
                f"`{_sym_name(e.get('source'))}` → `{_sym_name(e.get('target'))}`"
                f"（{e.get('source_community')} → {e.get('target_community')}）"
                for e in coupling_edges[:4]
            )
        )
    hubs = [h for h in ((details.get("hubs") or {}).get("nodes") or []) if isinstance(h, dict)]
    if hubs:
        lines.append(
            "- **高中心度变更符号**："
            + "；".join(
                f"`{_sym_name(h.get('qualified_name'))}`（度 {h.get('degree')}、排名 {h.get('rank')}）"
                for h in hubs[:3]
            )
        )
    if removed:
        lines.append(
            "- **删除符号**："
            + "；".join(
                f"`{_sym_name(r.get('qualified_name') or r.get('name'))}`（残留引用 {r.get('users', 0)}）"
                for r in removed[:5]
            )
        )
    return "\n".join(lines)


def _section_risk(a: dict) -> str:
    if not _crg_available(a):
        return "## 三、风险评分（确定性模型）\n\n- CRG 图分析不可用，无法计算确定性风险评分。"
    r = _risk(a)
    d = a.get("detect") or {}
    lines = ["## 三、风险评分（确定性模型）", ""]
    lines.append(
        f"**总分：{r['score']:.1f} / 100 · {r['level']}**"
        "（高 ≥70 / 中 40–69 / 低 <40；由 CRG 结构化事实确定性计算，模型不可改分）"
    )
    lines.append("")
    lines.append("| 维度 | 权重 | 计算依据（CRG 事实） | 得分 |")
    lines.append("|---|---|---|---|")
    for row in r["rows"]:
        lines.append(f"| {row['name']} | {row['weight']} | {row['detail']} | {row['score']:.1f} |")
    lines.append(f"| **合计** | **100** | — | **{r['score']:.1f}（{r['level']}）** |")
    lines.append("")
    lines.append("计分规则（各分项取 min(1, x/阈值) 封顶后乘权重）：")
    lines.append("- 爆炸范围(25) = 10×min(1,受影响文件/30) + 10×min(1,受影响符号/60) + 5×min(1,未解析调用点/100)")
    lines.append("- 测试覆盖(20) = 20×min(1,未覆盖变更符号/max(5,变更代码符号))")
    lines.append("- 安全敏感(15) = 15×min(1,命中安全关键词的变更符号/5)")
    lines.append(
        "- 流程与耦合(15) = 4×min(1,受影响流程/10) + 4×最高流程关键度 + "
        "4×min(1,跨社区调用/5) + 3×min(1,触及社区/4)"
    )
    lines.append(
        "- 变更规模(10) = 4×min(1,变更文件/20) + 4×min(1,变更代码符号/30) + "
        "2×min(1,大函数(≥60行)/3)"
    )
    lines.append("- CRG 节点风险(15) = 15×CRG 最高节点风险(0–1)")
    lines.append(
        f"- 参考：CRG detect-changes 聚合风险 {d.get('risk_score', '—')}；"
        "CRG 节点风险由 CRG 按 流程/跨社区/测试/安全/调用方/变更频次 加权。"
    )
    risk_nodes = [x for x in ((d.get("details") or {}).get("risk") or []) if isinstance(x, dict)]
    if risk_nodes:
        tops = sorted(risk_nodes, key=lambda x: -(x.get("risk_score") or 0))[:3]
        parts = []
        for x in tops:
            sig = x.get("signals") or {}
            sig_txt = "、".join(
                f"{k} {v.get('score')}" for k, v in sig.items() if isinstance(v, dict) and (v.get("score") or 0) > 0
            )
            parts.append(
                f"`{_sym_name(x.get('qualified_name'))}` {float(x.get('risk_score') or 0):.2f}"
                + (f"（{sig_txt}）" if sig_txt else "")
            )
        lines.append("- CRG 节点风险 Top：" + "；".join(parts))
    return "\n".join(lines)


def _section_findings(a: dict, issues: list[dict] | None = None) -> str:
    det_findings = _findings(a)
    llm_issues = normalize_issues(issues) if issues is not None else []
    items: list[dict] = []
    for idx, f in enumerate(det_findings):
        items.append({**f, "order": idx})
    for idx, i in enumerate(llm_issues):
        items.append(
            {
                "severity": i["severity"],
                "title": "AI 评审发现",
                "file": i["file"],
                "line": i["line"],
                "note": i["note"],
                "source": "AI 评审",
                "order": len(det_findings) + idx,
            }
        )
    items.sort(
        key=lambda x: (
            SEVERITY_ORDER.get(x["severity"], 1),
            0 if x.get("source") == "CRG 图分析" else 1,
            x.get("order", 0),
        )
    )
    lines = ["## 四、发现与建议（按严重程度排序）", ""]
    if not items:
        lines.append("- 未发现需要列出的问题。")
        return "\n".join(lines)
    counts = Counter(i["severity"] for i in items)
    lines.append(
        f"- 共 {len(items)} 条：高 {counts.get('high', 0)} / 中 {counts.get('mid', 0)} / 低 {counts.get('low', 0)}"
        f"（CRG 自动发现 {len(det_findings)} 条 + AI 评审 {len(llm_issues)} 条）"
    )
    lines.append("")
    for idx, it in enumerate(items, 1):
        sev = SEVERITY_CN.get(it["severity"], it["severity"])
        loc = ""
        if it.get("file"):
            loc = f" — `{it['file']}" + (f":{it['line']}" if it.get("line") else "") + "`"
        lines.append(f"{idx}. **【{sev}】{it['title']}**{loc} · 来源：{it['source']}")
        if it.get("note"):
            lines.append(f"   - {it['note']}")
    return "\n".join(lines)


def _context_section(a: dict) -> str:
    ctx = a.get("context_text") or ""
    if not ctx.strip():
        return ""
    body = ctx[:CONTEXT_CAP]
    if len(ctx) > CONTEXT_CAP:
        body += f"\n…（已截断：全文 {len(ctx)} 字符，仅显示前 {CONTEXT_CAP} 字符）"
    label = a.get("context_label") or "git diff"
    return f"## {label}\n{body}"


def render_evidence(a: dict) -> str:
    """给评审模型的综合事实（一至四节 + 变更区域源码），不是原始工具输出拼接。"""
    sections: list[str] = []
    if _crg_available(a):
        sections = [
            _section_summary(a),
            _section_blast(a),
            _section_risk(a),
            _section_findings(a),
        ]
    ctx = _context_section(a)
    if ctx:
        sections.append(ctx)
    return "\n\n".join(s for s in sections if s)


def compose_report(a: dict, parsed: dict, meta: dict | None = None) -> str:
    """把确定性分析 + 模型结论合成一份完整评审报告（写入 mr_review.summary）。"""
    meta = meta or {}
    mr = meta.get("mr") or {}
    verdict = str(parsed.get("verdict") or "approve")
    verdict_cn = {"approve": "✅ 可批准", "modify": "⚠️ 需修改"}.get(verdict, verdict)
    summary = str(parsed.get("summary") or "").strip()
    issues = normalize_issues(parsed.get("issues"))
    risk = _risk(a) if _crg_available(a) else None

    project = str(meta.get("project_path") or "").strip()
    iid = mr.get("iid")
    mr_label = ""
    if project and iid is not None:
        mr_label = f"`{project} !{iid}` · "
    elif iid is not None:
        mr_label = f"`!{iid}` · "
    target = meta.get("base") or mr.get("target_branch") or ""
    sha = str(mr.get("sha") or "")

    lines = ["# 🤖 经纬AI研发交付平台 AI MR 评审报告", ""]
    lines.append(f"> **MR**：{mr_label}{mr.get('title') or ''}")
    lines.append(
        f"> **提交**：`{sha[:8]}` · `{mr.get('source_branch') or ''}` → `{target}` · "
        f"作者：{mr.get('author') or '—'}"
    )
    lines.append(f"> **评审结论**：**{verdict_cn}（{verdict}）** — {summary or '（无）'}")
    if risk:
        lines.append(
            f"> **风险评分**：**{risk['score']:.1f} / 100 · {risk['level']}**（确定性模型，详见第三节）"
        )
    else:
        lines.append("> **风险评分**：CRG 图分析不可用，未计算")
    cf = (a.get("detect") or {}).get("changed_functions") or []
    lines.append(f"> **改动规模**：{len(a.get('files') or [])} 个文件、{len(cf)} 个 CRG 变更符号")
    lines.append("")

    lines.append(_section_summary(a))
    lines.append("")
    lines.append(_section_blast(a))
    lines.append("")
    lines.append(_section_risk(a))
    lines.append("")
    lines.append(_section_findings(a, issues))
    lines.append("")
    lines.append("## 五、评审结论")
    lines.append("")
    lines.append(f"- **结论：{verdict_cn}（{verdict}）**")
    lines.append(f"- **结论摘要**：{summary or '（无）'}")
    if risk:
        lines.append(f"- **确定性风险评分**：{risk['score']:.1f} / 100（{risk['level']}）")
    det_count = len(_findings(a))
    sev_counts = Counter([f["severity"] for f in _findings(a)] + [i["severity"] for i in issues])
    lines.append(
        f"- **发现统计**：CRG 自动发现 {det_count} 条 + AI 评审问题 {len(issues)} 条"
        f"（高 {sev_counts.get('high', 0)} / 中 {sev_counts.get('mid', 0)} / 低 {sev_counts.get('low', 0)}）"
    )
    graph = ((a.get("detect") or {}).get("details") or {}).get("graph") or {}
    graph_txt = ""
    if graph:
        graph_txt = (
            f"；图规模：{graph.get('nodes', '?')} 节点 / {graph.get('edges', '?')} 边 / "
            f"{graph.get('files', '?')} 文件 / {graph.get('communities', '?')} 社区 / "
            f"{graph.get('flows', '?')} 流程"
        )
    lines.append(
        "- **分析依据**：code-review-graph v"
        f"{graph.get('version', '2.4')}（detect-changes / impact / review-context / "
        f"query_graph: callers_of, callees_of, tests_for）{graph_txt}。"
    )
    lines.append(
        "- **说明**：变更摘要、爆炸范围、风险评分与 CRG 自动发现由评审图结构化事实确定性生成；"
        "结论与 AI 评审问题由评审模型依据上述事实给出。"
    )
    return "\n".join(lines)
