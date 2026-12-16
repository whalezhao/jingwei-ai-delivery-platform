"""流程编排、门禁、定时计划、功能树的纯逻辑回归。

这几处算错都是「静默给出错误结论」：图环没拦住会让执行卡死，门禁放宽会把
未通过的批次放过，cron 算错会漏跑或重复跑。
"""

import uuid
from datetime import UTC, datetime

import pytest

from app.feature_tree import descendant_ids, path_of, would_cycle
from app.orchestration import (
    dag_layers,
    evaluate_condition,
    skip_reason,
    validate_graph,
)
from app.quality_gate import gate_result
from app.scheduler import compute_next_run, validate_schedule

A, B, C, D = (uuid.uuid4() for _ in range(4))


# ------------------------------------------------------------------ 编排图


def test_validate_graph_accepts_diamond():
    edges = [(B, A), (C, A), (D, B), (D, C)]
    assert validate_graph([A, B, C, D], edges) == []


def test_validate_graph_rejects_self_and_duplicate_and_missing():
    errors = validate_graph([A, B], [(A, A), (B, A), (B, A), (C, A)])
    text = "；".join(errors)
    assert "不能依赖自己" in text
    assert "重复" in text
    assert "两端必须都在编排里" in text


def test_validate_graph_reports_cycle():
    errors = validate_graph([A, B], [(A, B), (B, A)])
    assert len(errors) == 1
    assert "循环依赖" in errors[0]


def test_dag_layers_parallel_branches_share_layer():
    layers = dag_layers([A, B, C], [(B, A), (C, A)])
    assert [set(layer) for layer in layers] == [{A}, {B, C}]


def test_dag_layers_raises_on_cycle():
    with pytest.raises(ValueError):
        dag_layers([A, B], [(A, B), (B, A)])


# ------------------------------------------------------------------ 条件


def test_condition_eq_contains_numeric():
    assert evaluate_condition({"variable": "FLOW_X", "op": "eq", "value": "1"}, {"FLOW_X": 1})
    assert not evaluate_condition({"variable": "FLOW_X", "value": "1"}, {})
    assert evaluate_condition(
        {"variable": "FLOW_X", "op": "contains", "value": "ok"},
        {"FLOW_X": "status=ok"},
    )
    assert evaluate_condition({"variable": "N", "op": "gt", "value": 1}, {"N": "2"})
    assert not evaluate_condition({"variable": "N", "op": "gt", "value": 1}, {"N": "x"})


def test_condition_without_variable_passes():
    assert evaluate_condition(None, None)
    assert evaluate_condition({"op": "eq"}, {})


def test_skip_reason_is_bounded():
    assert len(skip_reason("用例" * 200)) <= 255


# ------------------------------------------------------------------ 门禁


def _gate(**kwargs):
    base = {
        "enabled": True,
        "min_pass_rate": 0.9,
        "fail_on_p0": False,
        "batch_active": False,
        "runs": [{"status": "succeeded", "total": 10, "passed": 10, "failed": 0}],
        "failed_p0": 0,
    }
    base.update(kwargs)
    return gate_result(**base)


def test_gate_disabled_passes():
    assert _gate(enabled=False)["status"] == "disabled"


def test_gate_pending_while_running():
    gate = _gate(batch_active=True)
    assert gate["status"] == "pending"
    assert gate["reasons"] == ["批次尚未结束"]


def test_gate_ignores_excluded_runs():
    gate = _gate(
        runs=[
            {"status": "succeeded", "total": 4, "passed": 4},
            {"status": "failed", "failure_kind": "model", "total": 6, "failed": 6},
        ]
    )
    assert gate["status"] == "passed", gate
    assert gate["excluded_runs"] == 1


def test_gate_fails_on_low_rate_and_p0():
    gate = _gate(
        fail_on_p0=True,
        failed_p0=1,
        runs=[{"status": "succeeded", "total": 10, "passed": 5, "failed": 5}],
    )
    assert gate["status"] == "failed"
    assert any("P0" in reason for reason in gate["reasons"])
    assert any("通过率" in reason for reason in gate["reasons"])


def test_gate_no_data_when_all_excluded():
    gate = _gate(runs=[{"status": "failed", "failure_kind": "network", "total": 2}])
    assert gate["status"] == "no_data"


# ------------------------------------------------------------------ 定时


def test_validate_schedule_messages():
    assert validate_schedule("0 9 * * *", "") == ("0 9 * * *", "Asia/Shanghai")
    with pytest.raises(ValueError, match="5 段"):
        validate_schedule("0 9 * *", "Asia/Shanghai")
    with pytest.raises(ValueError, match="不合法"):
        validate_schedule("0 9 * * 8", "Asia/Shanghai")
    with pytest.raises(ValueError, match="时区不存在"):
        validate_schedule("0 9 * * *", "Mars/Base")


def test_compute_next_run_is_utc_and_forward():
    base = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)  # 北京时间 08:00
    nxt = compute_next_run("0 9 * * *", "Asia/Shanghai", base=base)
    assert nxt.tzinfo is not None
    assert nxt.utcoffset().total_seconds() == 0
    assert nxt == datetime(2026, 1, 1, 1, 0, tzinfo=UTC)


# ------------------------------------------------------------------ 功能树


def test_descendant_ids_expands_subtree():
    parent_of = {A: None, B: A, C: B, D: None}
    assert descendant_ids(parent_of, [A]) == {A, B, C}
    assert descendant_ids(parent_of, [D]) == {D}
    assert descendant_ids(parent_of, [uuid.uuid4()]) == set()


def test_would_cycle_detects_ancestor():
    parent_of = {A: None, B: A, C: B}
    assert would_cycle(parent_of, A, C)
    assert not would_cycle(parent_of, C, D)


def test_path_of_root_to_leaf():
    parent_of = {A: None, B: A, C: B}
    names = {A: "系统", B: "模块", C: "子功能"}
    assert path_of(parent_of, names, C) == ["系统", "模块", "子功能"]