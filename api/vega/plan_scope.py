"""解析方案「改动点（按仓库）」小节，判定每个关联仓是否需要迭代。

方案定稿时据此只给需要改动的仓建开发任务；plan_coverage 提示用同一份解析结果。
每个仓小节的三种判定：
- change：明确有改动（显式标记「是」，或旧方案里列出了改动内容）
- no_change：明确无改动（显式标记「否」，或旧方案只有无改动说明）
- unknown：没写该仓小节或无法判定 → 调用方沿用旧行为（给全部关联系统建任务）
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

from .models import System

ScopeStatus = Literal["change", "no_change", "unknown"]
CHANGE: ScopeStatus = "change"
NO_CHANGE: ScopeStatus = "no_change"
UNKNOWN: ScopeStatus = "unknown"

_H2_RE = re.compile(r"^##[ \t]+(.+?)[ \t]*$", re.M)
_H3_RE = re.compile(r"^###[ \t]+(.+?)[ \t]*$", re.M)

# 小节第一行的显式标记：- 是否有改动：是 / - 是否有改动：否（无改动）
_MARKER_RE = re.compile(
    r"^\s*(?:\*\*)?(?:[-*+]\s*)?(?:\*\*)?(?:本仓|该仓|该仓库|此仓)?\s*"
    r"(?:是否有改动|有无改动)(?:\*\*)?\s*[:：]\s*(?:\*\*)?\s*([是否有无])"
)

_NO_CHANGE_PREFIX_RE = re.compile(
    r"^(?:[-*+]\s*)?(?:\*\*)?"
    r"(?:(?:本仓|该仓|该仓库|此仓|此仓库|本仓库)?\s*"
    r"(?:无改动|无需改动|无需修改|无需变更|不需要改动|不需要修改|不改动)"
    r"|(?:改动点?|改动说明)\s*[:：]\s*(?:无|没有|无改动|无需改动))"
)
_NO_CHANGE_ANY_RE = re.compile(
    r"无改动|无需改动|无需修改|无需变更|不需要改动|不需要修改|不改动"
)
_HEADING_NO_CHANGE_RE = re.compile(
    r"无改动|无需改动|无需修改|无需变更|不需要改动|不需要修改"
)
_PATH_BOUND = r"A-Za-z0-9_./-"


@dataclass(frozen=True)
class PlanScope:
    statuses: dict[int, ScopeStatus] = field(default_factory=dict)
    covered: set[int] = field(default_factory=set)
    has_section: bool = False


def _extract_change_section(plan: str) -> str | None:
    """取「## ...改动点...」一节正文（到下一个二级标题为止）。"""
    heads = list(_H2_RE.finditer(plan))
    for i, m in enumerate(heads):
        if "改动点" in m.group(1):
            end = heads[i + 1].start() if i + 1 < len(heads) else len(plan)
            return plan[m.end() : end]
    return None


def _split_subsections(section: str) -> list[tuple[str, str]]:
    heads = list(_H3_RE.finditer(section))
    out: list[tuple[str, str]] = []
    for i, m in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(section)
        out.append((m.group(1).strip(), section[m.end() : end]))
    return out


def _clean_heading(heading: str) -> str:
    """去掉标题里的注释（如「（主仓，后端）」）和 markdown 修饰，统一小写。"""
    h = re.split(r"[（(]", heading, maxsplit=1)[0]
    return h.strip().strip("`*_ ").strip().lower()


def _has_token(text: str, token: str) -> bool:
    if not token:
        return False
    pat = rf"(?<![{_PATH_BOUND}]){re.escape(token)}(?![{_PATH_BOUND}])"
    return re.search(pat, text) is not None


def _match_system(heading: str, systems: list[System]) -> System | None:
    h = _clean_heading(heading)
    path_hits = [s for s in systems if s.path and _has_token(h, s.path.lower())]
    if len(path_hits) == 1:
        return path_hits[0]
    if path_hits:
        # 多命中时取最长的 path；同长无法唯一归属
        path_hits.sort(key=lambda s: len(s.path or ""), reverse=True)
        if len(path_hits[0].path or "") > len(path_hits[1].path or ""):
            return path_hits[0]
        return None
    name_hits = [s for s in systems if s.name and _has_token(h, s.name.lower())]
    if len(name_hits) == 1:
        return name_hits[0]
    exact = [s for s in name_hits if h == (s.name or "").lower()]
    return exact[0] if len(exact) == 1 else None


def _first_non_empty_line(body: str) -> str:
    for line in body.splitlines():
        if line.strip():
            return line.strip()
    return ""


def _only_no_change(body: str) -> bool:
    lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
    if not lines:
        return False
    if any("```" in ln for ln in lines):
        return False
    return all(_NO_CHANGE_ANY_RE.search(ln) for ln in lines)


def _section_status(heading: str, body: str) -> ScopeStatus:
    first = _first_non_empty_line(body)
    m = _MARKER_RE.match(first)
    if m:
        return CHANGE if m.group(1) in ("是", "有") else NO_CHANGE
    if not first:
        return NO_CHANGE if _HEADING_NO_CHANGE_RE.search(heading) else UNKNOWN
    if _NO_CHANGE_PREFIX_RE.match(first):
        return NO_CHANGE
    if _only_no_change(body):
        return NO_CHANGE
    if _HEADING_NO_CHANGE_RE.search(heading):
        return NO_CHANGE
    return CHANGE


def parse_plan_scope(plan: str | None, systems: list[System]) -> PlanScope:
    """解析方案对各关联系统的改动判定；没有「改动点」节时全部 unknown。"""
    statuses: dict[int, ScopeStatus] = {s.id: UNKNOWN for s in systems}
    scope = PlanScope(statuses=statuses)
    if not plan or not systems:
        return scope
    section = _extract_change_section(plan)
    if section is None:
        return scope
    buckets: dict[int, list[ScopeStatus]] = {}
    covered: set[int] = set()
    for heading, body in _split_subsections(section):
        s = _match_system(heading, systems)
        if s is None:
            continue
        covered.add(s.id)
        buckets.setdefault(s.id, []).append(_section_status(heading, body))
    for sid, states in buckets.items():
        if CHANGE in states:
            statuses[sid] = CHANGE
        elif all(st == NO_CHANGE for st in states):
            statuses[sid] = NO_CHANGE
        else:
            statuses[sid] = UNKNOWN
    return PlanScope(statuses=statuses, covered=covered, has_section=True)


def needs_iteration(status: ScopeStatus | None) -> bool:
    """只有明确无改动才跳过；unknown 沿用旧行为（建任务）。"""
    return status != NO_CHANGE
