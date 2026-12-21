"""方案「改动点（按仓库）」解析：显式标记优先、旧方案保守启发、无法判定回退 unknown。"""

from __future__ import annotations

from types import SimpleNamespace

from vega.plan_scope import CHANGE, NO_CHANGE, UNKNOWN, parse_plan_scope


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
