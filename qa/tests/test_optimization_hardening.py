"""2026-12 优化批次（T14）的回归测试。

覆盖：批次统一收尾 finalize_batch 的三条终态路径与幂等、保留数量常量统一、
render_config 单次占位替换、resultFile 越界校验、apply_step_options 合并、
refresh_stability 批量查询/写入、系统功能/用例计数接口。

不连库：用轻量 FakeDb 记录执行的语句并按 SQL 形态返回结果。
"""

import asyncio
import importlib
import inspect
import json
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import yaml

import worker as worker_mod
from app import ai_review, batch_finalize, notify as notify_mod


class FakeResult:
    def __init__(self, rows=None, rowcount=0):
        self._rows = list(rows or [])
        self.rowcount = rowcount

    def scalars(self):
        return list(self._rows)

    def all(self):
        return list(self._rows)

    def first(self):
        return self._rows[0] if self._rows else None

    def scalar_one_or_none(self):
        return self._rows[0] if self._rows else None


class FakeDb:
    def __init__(self, handler):
        self.handler = handler
        self.statements = []
        self.commits = 0
        self.rollbacks = 0

    async def execute(self, stmt):
        self.statements.append(stmt)
        return self.handler(str(stmt), stmt)

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1

    async def get(self, model, key):
        return SimpleNamespace(id=key)


class FakeSession:
    def __init__(self, db):
        self.db = db

    async def __aenter__(self):
        return self.db

    async def __aexit__(self, *exc):
        return False


# --------------------------------------------------------------- finalize_batch


def _patch_finalize(monkeypatch):
    calls = {"enqueue": [], "notify": [], "merge": []}

    async def enqueue(db, batch_id):
        calls["enqueue"].append(batch_id)

    async def notify(db, batch):
        calls["notify"].append(batch.id)

    async def merge(batch_id):
        calls["merge"].append(batch_id)

    monkeypatch.setattr(ai_review, "enqueue_batch_check", enqueue)
    monkeypatch.setattr(notify_mod, "notify_batch_finished", notify)
    monkeypatch.setattr(batch_finalize, "merge_batch_report", merge)
    return calls


def _finalize_db(statuses, claim_times=1):
    state = {"claims_left": claim_times}

    def handler(sql, stmt):
        if sql.lstrip().upper().startswith("SELECT"):
            return FakeResult(rows=statuses)
        if state["claims_left"] > 0:
            state["claims_left"] -= 1
            return FakeResult(rowcount=1)
        return FakeResult(rowcount=0)

    return FakeDb(handler)


def test_finalize_batch_waits_for_active_runs(monkeypatch):
    calls = _patch_finalize(monkeypatch)
    db = _finalize_db(["succeeded", "running"])
    assert asyncio.run(batch_finalize.finalize_batch(db, uuid.uuid4())) is False
    assert len(db.statements) == 1
    assert db.commits == 0
    assert calls == {"enqueue": [], "notify": [], "merge": []}


def test_finalize_batch_claims_once_and_is_idempotent(monkeypatch):
    calls = _patch_finalize(monkeypatch)
    batch_id = uuid.uuid4()
    db = _finalize_db(["succeeded", "failed"])

    assert asyncio.run(batch_finalize.finalize_batch(db, batch_id)) is True
    update_sql = str(db.statements[1])
    assert "completed_notified_at IS NULL" in update_sql
    assert calls["enqueue"] == [batch_id]
    assert calls["notify"] == [batch_id]
    assert calls["merge"] == [batch_id]
    assert db.commits == 1

    # 第二次调用（另一条路径同时看到全终态）：条件更新 rowcount=0，不再入队/通知/合并
    assert asyncio.run(batch_finalize.finalize_batch(db, batch_id)) is False
    assert calls == {"enqueue": [batch_id], "notify": [batch_id], "merge": [batch_id]}
    assert db.commits == 1


def test_finalize_batch_without_batch_is_noop(monkeypatch):
    calls = _patch_finalize(monkeypatch)
    db = _finalize_db(["succeeded"])
    assert asyncio.run(batch_finalize.finalize_batch(db, None)) is False
    assert db.statements == []
    assert calls == {"enqueue": [], "notify": [], "merge": []}


def test_finalize_batch_survives_notify_failure(monkeypatch):
    calls = _patch_finalize(monkeypatch)

    async def broken_notify(db, batch):
        raise RuntimeError("通知通道挂了")

    monkeypatch.setattr(notify_mod, "notify_batch_finished", broken_notify)
    db = _finalize_db(["failed"])
    assert asyncio.run(batch_finalize.finalize_batch(db, uuid.uuid4())) is True
    assert calls["merge"]  # 通知失败不能挡住聚合报告
    assert db.rollbacks == 1


# ------------------------------------------------------- 三条终态路径都调 finalize


def test_cancel_queued_run_finalizes_batch(monkeypatch):
    from app.api import runs as runs_mod

    batch_id = uuid.uuid4()
    run = SimpleNamespace(
        id=uuid.uuid4(),
        status="queued",
        task_id=uuid.uuid4(),
        batch_id=batch_id,
        ended_at=None,
    )
    db = FakeDb(lambda sql, stmt: FakeResult())

    async def fake_require(db_, run_id, user, minimum="view"):
        return run

    refreshed = []
    finalized = []

    async def refresh(db_, task_id):
        refreshed.append(task_id)

    async def finalize(db_, b):
        finalized.append(b)

    monkeypatch.setattr(runs_mod, "_require_run", fake_require)
    monkeypatch.setattr(runs_mod, "refresh_task_status", refresh)
    monkeypatch.setattr(runs_mod, "finalize_batch", finalize)

    result = asyncio.run(runs_mod.cancel_run(run.id, object(), db))
    assert result == {"status": "cancelled"}
    assert run.status == "cancelled"
    assert refreshed == [run.task_id]
    assert finalized == [batch_id]
    assert db.commits == 1


def test_cancel_queued_run_swallows_finalize_error(monkeypatch):
    from app.api import runs as runs_mod

    run = SimpleNamespace(
        id=uuid.uuid4(),
        status="queued",
        task_id=uuid.uuid4(),
        batch_id=uuid.uuid4(),
        ended_at=None,
    )
    db = FakeDb(lambda sql, stmt: FakeResult())

    async def fake_require(db_, run_id, user, minimum="view"):
        return run

    async def refresh(db_, task_id):
        return None

    async def broken_finalize(db_, b):
        raise RuntimeError("收尾失败")

    monkeypatch.setattr(runs_mod, "_require_run", fake_require)
    monkeypatch.setattr(runs_mod, "refresh_task_status", refresh)
    monkeypatch.setattr(runs_mod, "finalize_batch", broken_finalize)

    result = asyncio.run(runs_mod.cancel_run(run.id, object(), db))
    assert result == {"status": "cancelled"}
    assert db.rollbacks == 1


def test_process_exception_finalizes_batch(monkeypatch):
    batch_id = uuid.uuid4()
    run = SimpleNamespace(
        id=uuid.uuid4(),
        status="running",
        task_id=uuid.uuid4(),
        batch_id=batch_id,
        ended_at=None,
        error_message=None,
    )
    db = FakeDb(lambda sql, stmt: FakeResult())

    async def _get(model, key):
        return run

    db.get = _get

    async def failing_process(run_id):
        raise RuntimeError("boom")

    refreshed = []
    finalized = []

    async def refresh(db_, task_id):
        refreshed.append(task_id)

    async def finalize(db_, b):
        finalized.append(b)

    monkeypatch.setattr(worker_mod, "_process", failing_process)
    monkeypatch.setattr(worker_mod, "SessionLocal", lambda: FakeSession(db))
    monkeypatch.setattr(worker_mod, "refresh_task_status", refresh)
    monkeypatch.setattr(worker_mod, "finalize_batch", finalize)

    asyncio.run(worker_mod.process(run.id))
    assert run.status == "failed"
    assert run.error_message == "执行异常中断：RuntimeError"
    assert refreshed == [run.task_id]
    assert finalized == [batch_id]
    assert db.commits == 1


def test_process_exception_skips_finalize_when_run_already_terminal(monkeypatch):
    run = SimpleNamespace(
        id=uuid.uuid4(),
        status="failed",
        task_id=uuid.uuid4(),
        batch_id=uuid.uuid4(),
        ended_at=None,
        error_message=None,
    )
    db = FakeDb(lambda sql, stmt: FakeResult())

    async def _get(model, key):
        return run

    db.get = _get

    async def failing_process(run_id):
        raise RuntimeError("boom")

    finalized = []

    async def finalize(db_, b):
        finalized.append(b)

    monkeypatch.setattr(worker_mod, "_process", failing_process)
    monkeypatch.setattr(worker_mod, "SessionLocal", lambda: FakeSession(db))
    monkeypatch.setattr(worker_mod, "finalize_batch", finalize)

    asyncio.run(worker_mod.process(run.id))
    assert finalized == []
    assert db.commits == 0


def test_recover_interrupted_sets_worker_lost_and_finalizes(monkeypatch):
    run_a, run_b = uuid.uuid4(), uuid.uuid4()
    task_id, batch_id = uuid.uuid4(), uuid.uuid4()
    updates = []

    def handler(sql, stmt):
        if getattr(stmt, "is_update", False):
            updates.append(stmt)
            return FakeResult(rowcount=2)
        if getattr(stmt, "is_delete", False):
            return FakeResult()
        if "batch_id" in sql:
            # 两条失联 run 同属一个 task/batch，加一条无 task/batch 的
            return FakeResult(rows=[(task_id, batch_id), (task_id, batch_id), (None, None)])
        return FakeResult(rows=[run_a, run_b])

    db = FakeDb(handler)
    refreshed = []
    finalized = []

    async def refresh(db_, tid):
        refreshed.append(tid)

    async def finalize(db_, bid):
        finalized.append(bid)

    monkeypatch.setattr(worker_mod, "refresh_task_status", refresh)
    monkeypatch.setattr(worker_mod, "finalize_batch", finalize)

    assert asyncio.run(worker_mod.recover_interrupted(db)) == 2
    assert len(updates) == 1
    params = updates[0].compile().params
    assert "worker_lost" in params.values()
    assert "failed" in params.values()
    assert refreshed == [task_id]
    assert finalized == [batch_id]
    assert db.commits == 1


def test_recover_interrupted_nothing_stuck(monkeypatch):
    def handler(sql, stmt):
        if getattr(stmt, "is_delete", False):
            return FakeResult()
        return FakeResult(rows=[])

    db = FakeDb(handler)
    finalized = []

    async def finalize(db_, bid):
        finalized.append(bid)

    monkeypatch.setattr(worker_mod, "finalize_batch", finalize)
    assert asyncio.run(worker_mod.recover_interrupted(db)) == 0
    assert finalized == []
    assert db.commits == 1


# ------------------------------------------------------------- 保留数量 / trim


def test_batch_keep_matches_artifact_keep_setting():
    from app.api.task_common import BATCH_KEEP
    from app.config import Settings, get_settings

    assert Settings.model_fields["artifact_keep_per_task"].default == 10
    assert BATCH_KEEP == get_settings().artifact_keep_per_task


def test_trim_task_batches_called_on_all_run_paths():
    # 每个会创建新批次的入口都要 trim，否则无人值守的定时回归会无限堆批次（旧 R7 缺陷）
    modules = (
        "app.api.ci",
        "app.api.tasks",
        "app.api.flows",
        "app.api.requirement_tests",
        "app.scheduler",
        "app.api.task_runs",
        "app.api.batches",
    )
    for name in modules:
        src = inspect.getsource(importlib.import_module(name))
        assert src.count("trim_task_batches(") >= 1, f"{name} 没有调用 trim_task_batches"


# ----------------------------------------------------------------- 占位符替换


def test_render_config_replaces_placeholders_once():
    from app.runner.staging import render_config

    run_id = uuid.uuid4()
    text = render_config(
        run_id=run_id,
        include_glob="cases/**/*.yaml",
        retry=2,
        tag_include=["smoke"],
        tag_exclude=[],
        base_url="http://127.0.0.1:8100",
        timeout_ms=45000,
        variables={"TOKEN": "__TIMEOUT__", "NOTE": "__RUN_ID__/__RETRY__"},
    )
    assert f"// run_id: {run_id}" in text
    assert "testTimeout: 45000," in text
    assert "retry: 2," in text
    # 变量值里的占位文本必须原样保留，不能被后续 replace 再替换一次
    assert '"TOKEN": "__TIMEOUT__"' in text
    assert '"NOTE": "__RUN_ID__/__RETRY__"' in text
    assert "http://127.0.0.1:8100" in text


# ------------------------------------------------------------- resultFile 越界


def _write_summary(tmp_path, result_files: list[str], name: str = "越界"):
    result_dir = tmp_path / "result"
    summary_dir = result_dir / "midscene-run-1"
    summary_dir.mkdir(parents=True)
    summary = {
        "projects": [
            {
                "cases": [
                    {
                        "name": name,
                        "status": "failed",
                        "attempts": [{"resultFile": rf} for rf in result_files],
                    }
                ]
            }
        ]
    }
    (summary_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    return result_dir, summary_dir


def test_parsers_reject_result_file_escaping_summary_dir(tmp_path):
    from app.runner.parsers import read_case_evidence, read_step_results

    (tmp_path / "secret.json").write_text(
        json.dumps({"caseIndex": 0, "steps": [{"status": "failed", "error": {"message": "泄露"}}]}),
        encoding="utf-8",
    )
    result_dir, _ = _write_summary(tmp_path, ["../../secret.json"])
    evidence = read_case_evidence(result_dir)
    assert len(evidence) == 1
    assert evidence[0]["steps"] == []
    assert read_step_results(result_dir) == []


def test_parsers_reject_absolute_result_file(tmp_path):
    from app.runner.parsers import read_step_results

    outside = tmp_path / "abs.json"
    outside.write_text(
        json.dumps({"caseIndex": 0, "steps": [{"status": "passed"}]}), encoding="utf-8"
    )
    result_dir, _ = _write_summary(tmp_path, [str(outside)])
    assert read_step_results(result_dir) == []


def test_parsers_read_relative_result_file(tmp_path):
    from app.runner.parsers import read_case_evidence, read_step_results

    result_dir, summary_dir = _write_summary(tmp_path, ["attempt-1.json"])
    (summary_dir / "attempt-1.json").write_text(
        json.dumps(
            {
                "caseIndex": 0,
                "steps": [{"status": "failed", "error": {"message": "按钮不存在"}}],
            }
        ),
        encoding="utf-8",
    )
    evidence = read_case_evidence(result_dir)
    assert len(evidence[0]["steps"]) == 1
    assert read_step_results(result_dir) == [
        {"case_index": 0, "step": 0, "status": "failed", "reason": "按钮不存在"}
    ]


# ----------------------------------------------------------- apply_step_options


def test_apply_step_options_merges_per_node():
    from app.ai_case import apply_step_options

    yaml_text = (
        "cases:\n"
        "  - name: 登录\n"
        "    steps:\n"
        "      - aiAct: 点击登录按钮\n"
        "      - aiWaitFor: 看到首页\n"
        "      - aiAssert:\n"
        "          prompt: 显示用户名\n"
        "      - aiAct: 打开搜索\n"
    )
    out = apply_step_options(
        yaml_text,
        [
            {"case_index": 0, "step": 0, "cache": False, "effort": "high", "context": " 深色主题 "},
            {"case_index": 0, "step": 1, "timeout_ms": 8000},
            {"case_index": 0, "step": 2, "message": "应显示 alice", "context": ""},
            {"case_index": 0, "step": 3, "cache": True, "deep_locate": True},
        ],
    )
    steps = yaml.safe_load(out)["cases"][0]["steps"]
    assert steps[0] == {
        "aiAct": {"prompt": "点击登录按钮", "options": {"effort": "high", "context": "深色主题"}}
    }
    assert steps[1] == {"aiWaitFor": {"prompt": "看到首页", "options": {"timeoutMs": 8000}}}
    assert steps[2] == {"aiAssert": {"prompt": "显示用户名", "message": "应显示 alice"}}
    assert steps[3] == {
        "aiAct": {"prompt": "打开搜索", "options": {"cacheable": True, "deepLocate": True}}
    }


def test_apply_step_options_no_overrides_returns_original():
    from app.ai_case import apply_step_options

    yaml_text = "cases:\n  - name: 空\n    steps:\n      - aiAct: 点击\n"
    assert apply_step_options(yaml_text, []) == yaml_text


# --------------------------------------------------------- refresh_stability


def test_refresh_stability_batches_queries_and_upsert():
    from app.runner import persist

    c1, c2 = uuid.uuid4(), uuid.uuid4()
    now = datetime.now(UTC)

    def handler(sql, stmt):
        if getattr(stmt, "is_insert", False):
            return FakeResult()
        if "GROUP BY" in sql.upper():
            return FakeResult(rows=[(c1, 3, 2, 1, now), (c2, 1, 1, 0, now)])
        return FakeResult(rows=[(c1, "failed"), (c2, "success")])

    db = FakeDb(handler)
    asyncio.run(persist.refresh_stability(db, [c1, c2]))
    # 聚合 1 条 + 最近状态 1 条 + 批量 upsert 1 条（原来每 case 各查一次、各 upsert 一次）
    assert len(db.statements) == 3
    upsert = db.statements[2]
    assert getattr(upsert, "is_insert", False)
    assert "ON CONFLICT" in str(upsert).upper()


def test_refresh_stability_no_rows_skips_upsert():
    from app.runner import persist

    db = FakeDb(lambda sql, stmt: FakeResult(rows=[]))
    asyncio.run(persist.refresh_stability(db, [uuid.uuid4()]))
    assert len(db.statements) == 1
    assert persist.refresh_stability is not None


# ----------------------------------------------------- 系统功能/用例计数接口


def test_feature_case_counts_groups_by_system():
    from app.api.systems import feature_case_counts

    def handler(sql, stmt):
        lowered = sql.lower()
        if "count(" in lowered and "is_active" in lowered:
            return FakeResult(rows=[(1, 7), (2, 2)])
        if "count(" in lowered:
            return FakeResult(rows=[(1, 4)])
        return FakeResult(rows=[1, 2, 3])

    db = FakeDb(handler)
    result = asyncio.run(feature_case_counts(user=SimpleNamespace(), db=db))
    assert result == {
        "1": {"features": 4, "cases": 7},
        "2": {"features": 0, "cases": 2},
        "3": {"features": 0, "cases": 0},
    }
    assert len(db.statements) == 3


def test_feature_case_counts_route_registered_before_system_id():
    from app.main import app

    paths = list(app.openapi()["paths"])
    assert "/api/systems/feature-case-counts" in paths
    # 必须排在 /api/systems/{system_id} 之前，否则会被当成 system_id="feature-case-counts"
    assert paths.index("/api/systems/feature-case-counts") < paths.index(
        "/api/systems/{system_id}"
    )
