"""CRG 综合评审报告：确定性风险评分、发现排序、报告合成与工具收集。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from vega import crg_review as cr


def _node(name: str, path: str, start: int, end: int, *, kind: str = "Function", test: bool = False, risk: float = 0.5):
    return {
        "id": f"{path}::{name}",
        "kind": kind,
        "name": name,
        "qualified_name": f"/repo/{path}::{name}",
        "file_path": f"/repo/{path}",
        "line_start": start,
        "line_end": end,
        "is_test": test,
        "risk_score": risk,
    }


def _analysis() -> dict:
    detect = {
        "risk_score": 0.7,
        "changed_functions": [
            _node("validateToken", "src/auth.py", 10, 90, risk=0.85),
            _node("helper", "src/auth.py", 100, 120, risk=0.4),
            _node("AdminLogin", "src/admin.py", 1, 30, kind="Class", risk=0.5),
            _node("test_token", "tests/test_auth.py", 1, 20, test=True, risk=0.1),
        ],
        "changed_yaml_paths": [{"file_path": "/repo/config/app.yml", "name": "$.auth"}],
        "changed_json_paths": [],
        "affected_flows": [
            {
                "id": 1,
                "name": "login",
                "entry_point_id": "x",
                "depth": 3,
                "node_count": 8,
                "file_count": 4,
                "criticality": 0.8,
                "path": ["/repo/src/auth.py::validateToken"],
                "steps": [],
            }
        ],
        "test_gaps_total": 3,
        "test_gaps_uncovered": 3,
        "test_gaps": [{"name": "validateToken", "qualified_name": "/repo/src/auth.py::validateToken", "coverage": "none"}],
        "removed_symbols": [],
        "details": {
            "risk": [
                {
                    "qualified_name": "/repo/src/auth.py::validateToken",
                    "file_path": "/repo/src/auth.py",
                    "line_start": 10,
                    "risk_score": 0.85,
                    "signals": {"security": {"score": 0.2, "count": 1}},
                }
            ],
            "gaps": {
                "total": 3,
                "hotspots": [
                    {
                        "qualified_name": "/repo/src/auth.py::validateToken",
                        "file_path": "/repo/src/auth.py",
                        "line_start": 10,
                        "callers": 2,
                        "flows": 1,
                        "coverage": "none",
                    }
                ],
            },
            "coupling": {
                "total": 2,
                "cross_community": 2,
                "edges": [
                    {
                        "source": "/repo/src/auth.py::validateToken",
                        "target": "/repo/src/admin.py::AdminLogin",
                        "kind": "CALLS",
                        "source_community": 1,
                        "target_community": 2,
                    }
                ],
            },
            "hubs": {
                "nodes": [
                    {"qualified_name": "/repo/src/auth.py::validateToken", "file_path": "/repo/src/auth.py", "degree": 12, "rank": 3}
                ]
            },
            "communities": {"in_graph": 3, "touched_total": 2, "touched": [{"id": 1, "name": "auth", "size": 10, "changed": 2}]},
            "impact": {
                "impacted_nodes": 5,
                "impacted_files": 3,
                "top_files": [{"file_path": "/repo/src/auth.py", "nodes": 3}],
                "callers": [
                    {
                        "qualified_name": "/repo/src/auth.py::validateToken",
                        "file_path": "/repo/src/auth.py",
                        "line_start": 10,
                        "total": 1,
                        "callers": [{"qualified_name": "/repo/src/app.py::route", "file_path": "/repo/src/app.py", "line_start": 5}],
                    }
                ],
            },
            "graph": {"nodes": 100, "edges": 200, "files": 20, "communities": 3, "flows": 5, "version": "2.4.0.1"},
        },
    }
    impact = {
        "impacted_files": [f"/repo/src/f{i}.py" for i in range(10)],
        "impacted_nodes": [{"id": i} for i in range(20)],
        "unresolved_call_sites": 30,
        "unmatched_files": ["/repo/src/unindexed.properties"],
        "edges": [
            {
                "source": "/repo/src/app.py::route",
                "target": "/repo/src/auth.py::validateToken",
                "kind": "CALLS",
                "file_path": "/repo/src/app.py",
                "line": 7,
            }
        ],
    }
    return {
        "repo": "/repo",
        "graph_repo": "/repo",
        "base": "master",
        "files": ["src/auth.py", "src/admin.py", "tests/test_auth.py", "config/app.yml"],
        "roots": ["/repo"],
        "detect": detect,
        "impact": impact,
        "queries": [
            {
                "symbol": "/repo/src/auth.py::validateToken",
                "callers": {"count": 1, "items": [{"qualified_name": "/repo/src/app.py::route", "file_path": "/repo/src/app.py", "line_start": 5}]},
                "callees": {"count": 0, "items": []},
                "tests": {"count": 0, "items": []},
            }
        ],
        "context_label": "CRG review-context",
        "context_text": "- **CRG 摘要**：ok\n```\nx\n```",
    }


def test_risk_is_deterministic_and_sum_of_rounded_rows():
    a = _analysis()
    r1 = cr._risk(a)
    r2 = cr._risk(a)
    assert r1 == r2
    assert r1["level"] == ("高" if r1["score"] >= 70 else "中" if r1["score"] >= 40 else "低")
    assert 0 <= r1["score"] <= 100
    assert round(sum(row["score"] for row in r1["rows"]), 1) == r1["score"]
    # 模型输出不影响分数：风险函数根本不接收 parsed
    parsed = {"verdict": "approve", "summary": "ok", "issues": []}
    report = cr.compose_report(a, parsed, {"mr": {"iid": 1, "sha": "abc12345"}})
    assert f"{r1['score']:.1f} / 100" in report
    assert "模型不可改分" in report


def test_risk_low_for_small_change():
    a = _analysis()
    a["detect"]["changed_functions"] = [_node("tiny", "src/x.py", 1, 3, risk=0.1)]
    a["detect"]["affected_flows"] = []
    a["detect"]["test_gaps_total"] = 0
    a["detect"]["details"] = {"risk": [], "gaps": {"total": 0, "hotspots": []}, "impact": {}}
    a["impact"] = None
    r = cr._risk(a)
    assert r["score"] < 40 and r["level"] == "低"


def test_findings_sorted_by_severity_and_cover_categories():
    findings = cr._findings(_analysis())
    sevs = [cr.SEVERITY_ORDER[f["severity"]] for f in findings]
    assert sevs == sorted(sevs)
    titles = " ".join(f["title"] for f in findings)
    for kw in ("测试覆盖", "安全", "大函数", "跨社区", "流程", "覆盖缺口"):
        assert kw in titles or kw in " ".join(f.get("detail", "") for f in findings), kw


def test_normalize_issues_sort_and_aliases():
    issues = cr.normalize_issues(
        [
            {"file": "a.py", "line": "x", "severity": "critical", "note": "bad"},
            {"file": "b.py", "line": 7, "severity": "info", "note": "minor"},
            {"file": "c.py", "line": 9, "severity": "medium", "note": "mid"},
            "garbage",
        ]
    )
    assert [i["severity"] for i in issues] == ["high", "mid", "low"]
    assert issues[0]["line"] == 0 and issues[1]["line"] == 9 and issues[2]["line"] == 7
    assert set(issues[0]) == {"file", "line", "severity", "note"}


def test_render_evidence_has_all_sections_and_caps_context():
    a = _analysis()
    a["context_text"] = "y" * 200_000
    ev = cr.render_evidence(a)
    for heading in ("## 一、变更摘要", "## 二、爆炸范围", "## 三、风险评分", "## 四、发现与建议", "## CRG review-context"):
        assert heading in ev
    assert "已截断" in ev
    assert len(ev) < 150_000


def test_compose_report_merges_ai_issues_sorted_with_source():
    a = _analysis()
    parsed = {
        "verdict": "modify",
        "summary": "存在权限校验缺失",
        "issues": [
            {"file": "src/auth.py", "line": 20, "severity": "low", "note": "命名建议"},
            {"file": "src/auth.py", "line": 15, "severity": "high", "note": "绕过校验", "description": "x"},
        ],
    }
    report = cr.compose_report(a, parsed, {"mr": {"iid": 9, "title": "fix auth", "sha": "deadbeef", "source_branch": "f", "target_branch": "master"}, "base": "master", "project_path": "p/backend"})
    assert report.startswith("# 🤖 经纬AI研发交付平台 AI MR 评审报告")
    assert "⚠️ 需修改（modify）" in report
    assert "绕过校验" in report and "来源：AI 评审" in report
    # 高严重度 AI 问题应排在低严重度之前
    assert report.index("绕过校验") < report.index("命名建议")
    assert "## 五、评审结论" in report


def test_collect_runs_selected_crg_tools(monkeypatch):
    calls: list[list[str]] = []

    def fake_run_json(cmd, timeout=180):
        calls.append(cmd)
        if "detect-changes" in cmd:
            return {
                "risk_score": 0.5,
                "changed_functions": [_node("validate", "a.py", 1, 10)],
                "details": {
                    "risk": [
                        {"qualified_name": "/repo/tests/test_a.py::test_validate", "file_path": "/repo/tests/test_a.py", "risk_score": 0.9},
                        {"qualified_name": "/repo/a.py::validate", "file_path": "/repo/a.py", "risk_score": 0.8},
                    ]
                },
            }
        if "impact" in cmd:
            return {"impacted_files": ["/repo/a.py"]}
        if "query" in cmd:
            return {"results": [{"qualified_name": "/repo/b.py::caller", "file_path": "/repo/b.py", "line_start": 2}], "result_count": 1}
        return None

    monkeypatch.setattr(cr, "_run_json", fake_run_json)
    monkeypatch.setattr(cr, "review_context", lambda repo, base, files: ("git diff", "D"))

    a = cr.collect(Path("/repo"), "master", ["a.py"], context_provider=None)
    assert a["detect"]["risk_score"] == 0.5 and a["impact"] == {"impacted_files": ["/repo/a.py"]}
    detect_cmd = next(c for c in calls if "detect-changes" in c)
    assert "--details" in detect_cmd and "all" in detect_cmd
    queries = [c for c in calls if "query" in c]
    # 只查询非测试的高风险符号，三种 pattern 各一次
    assert len(queries) == 3
    assert all("test_a.py" not in " ".join(c) for c in queries)
    assert {c[2] for c in queries} == {"callers_of", "callees_of", "tests_for"}
    assert a["queries"][0]["callers"]["count"] == 1
    assert a["context_label"] == "git diff" and a["context_text"] == "D"


def test_review_context_prefers_crg_venv_then_git(monkeypatch):
    import vega.crg_review as m

    monkeypatch.setattr(m, "_context_python", lambda: None)
    monkeypatch.setattr(m, "_git_out", lambda repo, *args: "diff-body")
    assert m.review_context(Path("/repo"), "master", ["a.py"]) == ("git diff", "diff-body")

    script_out = {
        "summary": "1 changed node",
        "risk": 0.5,
        "context": {"file_risk": {"a.py": 0.5}, "source_snippets": {"a.py": "1: x"}},
    }
    monkeypatch.setattr(m, "_context_python", lambda: "/usr/bin/python")
    monkeypatch.setattr(
        m.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout=json.dumps(script_out), stderr=""),
    )
    label, body = m.review_context(Path("/repo"), "master", ["a.py"])
    assert label == "CRG review-context"
    assert "变更区域源码快照" in body and "1: x" in body
