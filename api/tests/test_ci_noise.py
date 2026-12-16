"""CI 失败告警去噪：环境/流程/规范门禁类静默、构建测试类照发、拉取失败退回旧行为、30 分钟去重。"""

from __future__ import annotations

import logging
from datetime import timedelta

import pytest
from sqlalchemy import select

from vega import jobs as jobs_mod
from vega.config import get_settings
from vega.gitlab import GitlabClient
from vega.models import DevGroup, GitlabEvent, NotifyLog, utcnow


@pytest.fixture(autouse=True)
def _fresh_dedup():
    jobs_mod._ci_alert_at.clear()
    yield
    jobs_mod._ci_alert_at.clear()


def _payload(seeded, *, ref="feature/x", sha="deadbeef99", pipeline_id=31):
    person = seeded["person"]
    return {
        "project": {
            "id": seeded["project"].gitlab_project_id,
            "path_with_namespace": seeded["project"].path,
        },
        "user": {
            "username": person.gitlab_username,
            "name": person.name,
            "email": person.gitlab_email,
        },
        "object_attributes": {"id": pipeline_id, "status": "failed", "ref": ref, "sha": sha},
    }


def _patch_gitlab(monkeypatch, jobs, traces):
    async def fake_jobs(self, client, project_id, pipeline_id):
        return jobs

    async def fake_trace(self, client, project_id, job_id):
        value = traces[job_id]
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(GitlabClient, "pipeline_jobs", fake_jobs)
    monkeypatch.setattr(GitlabClient, "job_trace", fake_trace)


def _patch_notify(monkeypatch, calls):
    async def fake_notify(db, group, content, *, reason, mention=None):
        calls.append({"content": content, "reason": reason, "mention": list(mention or [])})
        return True

    monkeypatch.setattr(jobs_mod, "notify", fake_notify)


def _forbid_llm(monkeypatch):
    async def boom(*a, **k):
        raise AssertionError("环境类失败不应调用 LLM")

    monkeypatch.setattr(jobs_mod, "ask_llm", boom)


async def test_env_job_silent(db, seeded, monkeypatch):
    calls = []
    _patch_notify(monkeypatch, calls)
    _forbid_llm(monkeypatch)
    _patch_gitlab(
        monkeypatch,
        [{"id": 1, "name": "notify-qingtui", "stage": "deploy", "status": "failed"}],
        {1: "some trace"},
    )
    await jobs_mod.ci_failure_analysis(db, seeded["group"], seeded["project"], _payload(seeded))
    assert calls == []


@pytest.mark.parametrize(
    "extra,trace",
    [
        ({"failure_reason": "runner_system_failure"}, "exit 1"),
        ({}, "fatal: unable to access repo: Could not resolve host: gitlab.test"),
        ({}, "write error: No space left on device"),
        ({}, "ERROR: Job failed: execution took longer than 3600 seconds\njob时间到"),
        ({}, "docker: Error response from daemon: pull access denied"),
    ],
)
async def test_env_patterns_silent(db, seeded, monkeypatch, extra, trace):
    calls = []
    _patch_notify(monkeypatch, calls)
    _forbid_llm(monkeypatch)
    _patch_gitlab(
        monkeypatch,
        [{"id": 1, "name": "build", "stage": "build", "status": "failed", **extra}],
        {1: trace},
    )
    await jobs_mod.ci_failure_analysis(db, seeded["group"], seeded["project"], _payload(seeded))
    assert calls == []


@pytest.mark.parametrize(
    "name,stage",
    [
        ("Git-Lint", "lint"),
        ("eslint", "Quality-Gate"),
        ("commitlint", "check"),
        ("rule-check", "verify"),
    ],
)
async def test_lint_job_silent(db, seeded, monkeypatch, caplog, name, stage):
    calls = []
    _patch_notify(monkeypatch, calls)
    _forbid_llm(monkeypatch)
    _patch_gitlab(
        monkeypatch,
        [{"id": 1, "name": name, "stage": stage, "status": "failed"}],
        {1: "prettier: code style issues found"},
    )
    with caplog.at_level(logging.INFO, logger="vega.jobs"):
        await jobs_mod.ci_failure_analysis(
            db, seeded["group"], seeded["project"], _payload(seeded, ref=f"feature/{stage}")
        )
    assert calls == []
    assert "ci lint skipped" in caplog.text and "kind=lint" in caplog.text


async def test_lint_plus_build_still_alerts(db, seeded, monkeypatch):
    """lint 和构建同时失败：构建那半边必须照常分析告警，不能整条静默。"""
    calls = []
    _patch_notify(monkeypatch, calls)

    async def fake_llm(prompt, **kw):
        return "根因：编译失败"

    monkeypatch.setattr(jobs_mod, "ask_llm", fake_llm)
    _patch_gitlab(
        monkeypatch,
        [
            {"id": 1, "name": "eslint", "stage": "lint", "status": "failed"},
            {"id": 2, "name": "build", "stage": "build", "status": "failed"},
        ],
        {1: "style error", 2: "error TS1005"},
    )
    await jobs_mod.ci_failure_analysis(
        db, seeded["group"], seeded["project"], _payload(seeded, ref="feature/lint-build")
    )
    assert len(calls) == 1 and "根因：编译失败" in calls[0]["content"]


async def test_lint_warn_mode_sends_one_line(db, seeded, monkeypatch):
    calls = []
    _patch_notify(monkeypatch, calls)
    _forbid_llm(monkeypatch)
    monkeypatch.setattr(get_settings(), "ci_noise_silent", False)
    _patch_gitlab(
        monkeypatch,
        [{"id": 1, "name": "eslint", "stage": "lint", "status": "failed"}],
        {1: "style error"},
    )
    await jobs_mod.ci_failure_analysis(
        db, seeded["group"], seeded["project"], _payload(seeded, ref="feature/lint-warn")
    )
    assert len(calls) == 1
    assert "规范门禁类失败，未做 AI 分析" in calls[0]["content"]
    assert calls[0]["mention"] == []


async def test_failure_kind_logged(db, seeded, monkeypatch, caplog):
    """每次失败都记一条分类结果：env / lint / build-test / unknown。"""
    calls = []
    _patch_notify(monkeypatch, calls)

    async def fake_llm(prompt, **kw):
        return "根因：编译错误"

    monkeypatch.setattr(jobs_mod, "ask_llm", fake_llm)
    _patch_gitlab(
        monkeypatch,
        [{"id": 1, "name": "build", "stage": "build", "status": "failed"}],
        {1: "error TS1005"},
    )
    with caplog.at_level(logging.INFO, logger="vega.jobs"):
        await jobs_mod.ci_failure_analysis(
            db, seeded["group"], seeded["project"], _payload(seeded, ref="feature/kind")
        )
    assert "kind=build-test" in caplog.text


async def test_code_failure_alerts_with_llm(db, seeded, monkeypatch):
    calls = []
    _patch_notify(monkeypatch, calls)

    async def fake_llm(prompt, **kw):
        assert "npm ERR" in prompt
        return "根因：缺 build 脚本"

    monkeypatch.setattr(jobs_mod, "ask_llm", fake_llm)
    _patch_gitlab(
        monkeypatch,
        [{"id": 1, "name": "build", "stage": "build", "status": "failed"}],
        {1: "npm ERR! missing script: build"},
    )
    await jobs_mod.ci_failure_analysis(
        db, seeded["group"], seeded["project"], _payload(seeded, ref="feature/code")
    )
    assert len(calls) == 1
    assert calls[0]["reason"] == "ci_failed"
    assert "根因：缺 build 脚本" in calls[0]["content"]
    assert [p.id for p in calls[0]["mention"]] == [seeded["person"].id]


async def test_trace_failure_falls_back_to_old_behavior(db, seeded, monkeypatch):
    """trace 拉取中途失败：即使已拉到的日志像环境噪音，也不能静默，照常分析告警。"""
    calls = []
    _patch_notify(monkeypatch, calls)

    async def fake_llm(prompt, **kw):
        return "根因：环境问题需人工确认"

    monkeypatch.setattr(jobs_mod, "ask_llm", fake_llm)
    _patch_gitlab(
        monkeypatch,
        [
            {"id": 1, "name": "build", "stage": "build", "status": "failed"},
            {"id": 2, "name": "test", "stage": "test", "status": "failed"},
        ],
        {1: "Could not resolve host: gitlab.test", 2: RuntimeError("gitlab 502")},
    )
    await jobs_mod.ci_failure_analysis(db, seeded["group"], seeded["project"], _payload(seeded))
    assert len(calls) == 1
    assert "根因：环境问题需人工确认" in calls[0]["content"]


async def test_alert_dedup_30min(db, seeded, monkeypatch):
    calls, llm_calls = [], []
    _patch_notify(monkeypatch, calls)

    async def fake_llm(prompt, **kw):
        llm_calls.append(prompt)
        return "根因：编译错误"

    monkeypatch.setattr(jobs_mod, "ask_llm", fake_llm)
    _patch_gitlab(
        monkeypatch,
        [{"id": 1, "name": "build", "stage": "build", "status": "failed"}],
        {1: "error TS1005"},
    )
    payload = _payload(seeded, ref="feature/dup")
    await jobs_mod.ci_failure_analysis(db, seeded["group"], seeded["project"], payload)
    await jobs_mod.ci_failure_analysis(db, seeded["group"], seeded["project"], payload)
    assert len(calls) == 1 and len(llm_calls) == 1

    # 超过 30 分钟窗口后可再发
    jobs_mod._ci_alert_at[(seeded["project"].id, "feature/dup")] = utcnow() - timedelta(minutes=31)
    await jobs_mod.ci_failure_analysis(db, seeded["group"], seeded["project"], payload)
    assert len(calls) == 2


async def test_noise_warn_mode_sends_one_line(db, seeded, monkeypatch):
    calls = []
    _patch_notify(monkeypatch, calls)
    _forbid_llm(monkeypatch)
    monkeypatch.setattr(get_settings(), "ci_noise_silent", False)
    _patch_gitlab(
        monkeypatch,
        [{"id": 1, "name": "notify", "stage": "notify", "status": "failed"}],
        {1: "ping failed"},
    )
    await jobs_mod.ci_failure_analysis(db, seeded["group"], seeded["project"], _payload(seeded))
    assert len(calls) == 1
    assert "环境/流程类" in calls[0]["content"] and "命中：" in calls[0]["content"]


async def test_webhook_env_failure_silent_and_handled(client, db, seeded, monkeypatch):
    from vega.db import sessionmaker

    async with sessionmaker()() as s:
        group = await s.get(DevGroup, seeded["group"].id)
        secret = group.webhook_secret

    _forbid_llm(monkeypatch)
    _patch_gitlab(
        monkeypatch,
        [{"id": 1, "name": "notify-qingtui", "stage": "deploy", "status": "failed"}],
        {1: "notify script crashed"},
    )
    r = await client.post(
        "/webhooks/gitlab",
        json=_payload(seeded, ref="feature/wh-noise"),
        headers={"X-Gitlab-Event": "Pipeline Hook", "X-Gitlab-Token": secret},
    )
    assert r.status_code == 200, r.text

    n = len(
        (
            await db.scalars(
                select(NotifyLog).where(
                    NotifyLog.reason == "ci_failed", NotifyLog.group_id == seeded["group"].id
                )
            )
        ).all()
    )
    assert n == 0
    ev = await db.scalar(
        select(GitlabEvent)
        .where(GitlabEvent.group_id == seeded["group"].id, GitlabEvent.event_type == "Pipeline Hook")
        .order_by(GitlabEvent.id.desc())
    )
    assert ev and ev.handled_at is not None


POSEIDON_TRACE = """\
$ python3 /scripts/gitlab_poseidon_cicd_fe.py build --project wukuan --branch feature/x
Build triggered successfully. Build ID: 1321700
Build queued...
Build status unknown...
Build ID: 1321700 - Build result: False
Operation failed.
ERROR: Job failed: exit code 1
"""


def test_poseidon_trigger_failure_is_env():
    """Poseidon 触发脚本失败：trace 只有触发/轮询输出，判 env 静默。"""
    job = {
        "id": 350319,
        "name": "Package-Wukuan_Platform_Base",
        "stage": "Package",
        "status": "failed",
    }
    kind, detail = jobs_mod._ci_failure_kind([job], {350319: POSEIDON_TRACE})
    assert kind == "env"
    assert detail and "poseidon" in detail


def test_poseidon_poll_output_without_script_path_is_env():
    trace = (
        "Build triggered successfully. Build ID: 1321700\n"
        "Build status unknown...\n"
        "Build result: False\n"
    )
    job = {"id": 1, "name": "Package", "stage": "Package", "status": "failed"}
    kind, _ = jobs_mod._ci_failure_kind([job], {1: trace})
    assert kind == "env"


def test_real_build_error_trace_still_build_test():
    job = {"id": 2, "name": "build", "stage": "build", "status": "failed"}
    kind, _ = jobs_mod._ci_failure_kind(
        [job], {2: "error TS1005: ';' expected\nnpm ERR! code ELIFECYCLE"}
    )
    assert kind == "build-test"
