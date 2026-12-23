"""方案「改动点（按仓库）」解析：显式标记优先、旧方案保守启发、无法判定回退 unknown。"""

from __future__ import annotations

from types import SimpleNamespace

from vega.plan_scope import CHANGE, NO_CHANGE, UNKNOWN, parse_plan_scope, parse_rework_scope


def _systems() -> list:
    return [
        SimpleNamespace(id=1, path="team/repo", name="repo"),
        SimpleNamespace(id=2, path="team/svc2", name="svc2"),
        SimpleNamespace(id=3, path="team/svc3", name="svc3"),
    ]


def test_explicit_markers_win_over_body_content():
    plan = """## 3. 改动点（按仓库）

### team/repo（主仓）
- 是否有改动：是
**1) Api.java** — 新增接口
**2) Legacy.java** — **无改动**（入参透传）

### team/svc2（关联仓）
- 是否有改动：否（无改动）
本仓接口已兼容，无需修改，仅做回归验证。

### team/svc3
- **是否有改动**: 是（后端契约透传）
- 改一个文件
"""
    scope = parse_plan_scope(plan, _systems())
    assert scope.has_section
    assert scope.covered == {1, 2, 3}
    assert scope.statuses == {1: CHANGE, 2: NO_CHANGE, 3: CHANGE}


def test_individual_file_no_change_does_not_mark_repo_no_change():
    """真实方案里个别文件标「无改动」，不能把整仓判成无改动。"""
    plan = """## 3. 改动点（按仓库）

### base-services/cap/backend/app-cache（主仓，后端）
- 是否有改动：是
**1) CacheMonitorController.java** — **无改动**（入参对象扩展即可）
**2) CacheMonitorService.java** — 新增 topN 聚合

### base-services/cap/frontend/fe-cache（关联仓，前端）
**1) src/api/CacheMonitoring.ts** — **无改动**（FetchPrams 透传）
**2) src/views/Bar.vue** — 新增 TopNSelector
"""
    systems: list = [
        SimpleNamespace(id=1, path="base-services/cap/backend/app-cache", name="cache-be"),
        SimpleNamespace(id=2, path="base-services/cap/frontend/fe-cache", name="cache-fe"),
    ]
    scope = parse_plan_scope(plan, systems)
    assert scope.statuses == {1: CHANGE, 2: CHANGE}


def test_legacy_plan_heuristics():
    plan = """## 改动点（按仓库）

### team/repo
无改动。本需求复用既有接口，仅做回归验证。

### team/svc2
- 改 b.ts 的字段类型

### team/svc3
**1) c.ts** — **无改动**
**2) d.ts** — **无改动**
"""
    scope = parse_plan_scope(plan, _systems())
    assert scope.statuses == {1: NO_CHANGE, 2: CHANGE, 3: NO_CHANGE}
    assert scope.covered == {1, 2, 3}


def test_legacy_heading_only_no_change_and_empty_section():
    plan = """## 改动点（按仓库）

### team/repo（无改动）

### team/svc2
"""
    scope = parse_plan_scope(plan, _systems())
    # 标题注明无改动 → no_change；空小节判不出 → unknown（回退旧行为）
    assert scope.statuses == {1: NO_CHANGE, 2: UNKNOWN, 3: UNKNOWN}
    assert scope.covered == {1, 2}


def test_section_stops_at_next_h2_and_matches_path_then_name():
    plan = """## 3. 改动点（按仓库）

### svc2（关联仓）
- 是否有改动：是
- 改接口

## 4. 接口契约

### team/svc3
- 是否有改动：是
"""
    scope = parse_plan_scope(plan, _systems())
    # svc2 按 name 归到系统；team/svc3 只在接口契约节出现，不算改动点覆盖
    assert scope.covered == {2}
    assert scope.statuses == {1: UNKNOWN, 2: CHANGE, 3: UNKNOWN}


def test_no_section_or_empty_plan_is_all_unknown():
    systems = _systems()
    for plan in (None, "", "# 方案\n没有按仓变更节", "## 改动点（按仓库）\n没有三级标题"):
        scope = parse_plan_scope(plan, systems)
        assert scope.statuses == {1: UNKNOWN, 2: UNKNOWN, 3: UNKNOWN}
        assert not scope.covered


def test_missing_system_section_stays_unknown():
    plan = "## 改动点（按仓库）\n### team/repo\n- 是否有改动：是\n- a\n"
    scope = parse_plan_scope(plan, _systems())
    assert scope.statuses == {1: CHANGE, 2: UNKNOWN, 3: UNKNOWN}
    assert scope.covered == {1}


def test_bold_marker_yes_no_on_first_line():
    """方案模板规定第一行写 **是否有改动**：是/否（含带列表符号的写法）。"""
    plan = """## 3. 改动点（按仓库）

### team/repo（主仓）
**是否有改动**：是
- 改 api/a.py

### team/svc2（关联仓）
**是否有改动**：否
本仓无需修改。

### team/svc3（关联仓）
- **是否有改动**：否（无改动）
不涉及。
"""
    scope = parse_plan_scope(plan, _systems())
    assert scope.has_section
    assert scope.covered == {1, 2, 3}
    assert scope.statuses == {1: CHANGE, 2: NO_CHANGE, 3: NO_CHANGE}


def test_plan_prompt_requires_per_repo_change_marker():
    from vega.claude import _PLAN_MODE_PROMPT

    assert "## 3. 改动点（按仓库）" in _PLAN_MODE_PROMPT
    assert "**是否有改动**：是" in _PLAN_MODE_PROMPT
    assert "**是否有改动**：否" in _PLAN_MODE_PROMPT


def test_rework_marker_overrides_whole_plan_marker():
    """返工方案是完整修订版：整份方案「是」但本轮标「否」的仓不派发。"""
    plan = """## 6. 改动点（按仓库）

### team/repo（主仓，后端）
**是否有改动**：是
**本轮返工是否有改动**：是
- 修三处后端问题

### team/svc2（关联仓，前端）
**是否有改动**：是（R2 未变更前端方案）
**本轮返工是否有改动**：否（本轮评审问题不涉及前端，上轮 MR 已合并）
- 保留上一轮前端改动

### team/svc3（关联仓）
**是否有改动**：否
**本轮返工是否有改动**：否（无改动）
"""
    systems = _systems()
    # 初始口径不识别返工标记，仍按整份方案判定
    initial = parse_plan_scope(plan, systems)
    assert initial.statuses == {1: CHANGE, 2: CHANGE, 3: NO_CHANGE}
    assert initial.rework_marked is False

    scope = parse_plan_scope(plan, systems, rework=True)
    assert scope.rework_marked is True
    assert scope.statuses == {1: CHANGE, 2: NO_CHANGE, 3: NO_CHANGE}
    assert parse_rework_scope(plan, systems).statuses == scope.statuses


def test_rework_marker_yes_overrides_whole_plan_no():
    plan = """## 改动点（按仓库）

### team/repo
**是否有改动**：否
**本轮返工是否有改动**：是
- 本轮评审问题涉及本仓，需补改
"""
    scope = parse_rework_scope(plan, _systems())
    assert scope.statuses[1] == CHANGE
    assert scope.rework_marked is True


def test_rework_marker_variants_and_position():
    plan = """## 改动点（按仓库）

### team/repo
**是否有改动**：是
- 修接口
- **本轮返工是否有改动**：否（仅文档同步）
- 其他说明

### team/svc2
- 本轮返工有无改动：是
- 改一个文件

### team/svc3
本轮返工是否有改动: **否**
"""
    scope = parse_rework_scope(plan, _systems())
    assert scope.statuses == {1: NO_CHANGE, 2: CHANGE, 3: NO_CHANGE}


def test_rework_scope_without_rework_markers_falls_back_to_whole_plan():
    """旧返工方案没有本轮标记：回退整份方案改动点口径，不误判为无改动。"""
    plan = """## 改动点（按仓库）

### team/repo
- 是否有改动：是
- 改 api/a.py

### team/svc2
- 是否有改动：否（无改动）
"""
    legacy = parse_plan_scope(plan, _systems())
    rework_scope = parse_rework_scope(plan, _systems())
    assert rework_scope.statuses == legacy.statuses == {1: CHANGE, 2: NO_CHANGE, 3: UNKNOWN}
    assert rework_scope.covered == legacy.covered == {1, 2}
    assert rework_scope.rework_marked is False


def test_rework_scope_partial_markers_fallback_per_repo():
    """只有部分仓写了本轮标记：写了按本轮标记，没写的仓仍回退整份方案判定。"""
    plan = """## 改动点（按仓库）

### team/repo
**是否有改动**：是
**本轮返工是否有改动**：否

### team/svc2
**是否有改动**：否（无改动）
"""
    scope = parse_rework_scope(plan, _systems())
    assert scope.statuses == {1: NO_CHANGE, 2: NO_CHANGE, 3: UNKNOWN}
    assert scope.rework_marked is True
