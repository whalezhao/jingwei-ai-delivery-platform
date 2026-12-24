"""runner 结果回调可靠性：瞬时失败退避重试、本地落盘待发、重启后补发、done 不被 failed 覆盖。"""

from __future__ import annotations

import json

import httpx
import pytest

from vega import runner as runner_mod
from vega.runner import Runner

RESULT_SUFFIX = "/result"


class FakeResponse:
    def __init__(self, status_code: int = 200, text: str = "ok") -> None:
        self.status_code = status_code
        self.text = text

    def json(self) -> dict:
        return {"ok": True}


class ScriptedClient:
    """按脚本依次返回响应或抛异常；脚本用完后默认 200。记录每次 POST 的路径与 body。"""

    def __init__(self, script: list) -> None:
        self.script = list(script)
        self.calls: list[tuple[str, dict]] = []

    async def post(self, url: str, json=None, **kwargs):  # noqa: A002
        self.calls.append((url, json))
        step = self.script.pop(0) if self.script else FakeResponse(200)
        if isinstance(step, Exception):
            raise step
        return step


def _connect_error() -> httpx.ConnectError:
    req = httpx.Request("POST", "http://api.test/api/runner/tasks/1/result")
    return httpx.ConnectError("temporary failure in name resolution", request=req)


async def _make_runner(tmp_path, script: list) -> Runner:
    runner = Runner(workdir=tmp_path)
    await runner.client.aclose()
    runner.client = ScriptedClient(script)
    return runner


def _result_statuses(runner: Runner) -> list[str]:
    return [body["status"] for url, body in runner.client.calls if url.endswith(RESULT_SUFFIX)]


@pytest.fixture(autouse=True)
def _fast_retry(monkeypatch):
    monkeypatch.setattr(runner_mod, "RESULT_RETRY_BASE_S", 0.0)
    monkeypatch.setattr(runner_mod, "RESULT_RETRY_MAX_S", 0.0)


async def test_transport_error_retried_then_succeeds(tmp_path, caplog):
    runner = await _make_runner(tmp_path, [_connect_error(), _connect_error(), FakeResponse(200)])
    with caplog.at_level("WARNING"):
        await runner._result(11, "done", data={"ok": True})
    assert _result_statuses(runner) == ["done", "done", "done"]
    assert not runner._pending_path(11).exists()
    assert any("retry" in r.message.lower() for r in caplog.records)


async def test_5xx_retried_then_succeeds(tmp_path):
    runner = await _make_runner(tmp_path, [FakeResponse(503, "busy"), FakeResponse(502), FakeResponse(200)])
    await runner._result(12, "done")
    assert _result_statuses(runner) == ["done", "done", "done"]
    assert not runner._pending_path(12).exists()


async def test_exhausted_retry_persists_pending_and_next_process_replays(tmp_path):
    fails = [_connect_error() for _ in range(runner_mod.RESULT_RETRY_ATTEMPTS)]
    runner = await _make_runner(tmp_path, fails)
    await runner._result(22, "done", data={"text": "hi"})

    pending = runner._pending_path(22)
    assert pending.exists()
    saved = json.loads(pending.read_text(encoding="utf-8"))
    assert saved["task_id"] == 22
    assert saved["body"] == {"status": "done", "error": None, "data": {"text": "hi"}}

    # 模拟 runner 重启：新进程共用同一状态目录，启动后先补发成功的待发结果
    restarted = await _make_runner(tmp_path, [FakeResponse(200)])
    assert await restarted.retry_pending_results() == 1
    assert not restarted._pending_path(22).exists()
    assert _result_statuses(restarted) == ["done"]
    assert restarted.client.calls[0][1]["data"] == {"text": "hi"}


async def test_pending_backoff_skips_until_due(tmp_path):
    fails = [_connect_error() for _ in range(runner_mod.RESULT_RETRY_ATTEMPTS)]
    runner = await _make_runner(tmp_path, fails + [FakeResponse(503), FakeResponse(200)])
    await runner._result(23, "failed", "boom")
    assert runner._pending_path(23).exists()

    # 第一次补发仍 5xx：安排退避，下一次立即调用被跳过
    assert await runner.retry_pending_results() == 0
    assert runner._pending_path(23).exists()
    assert await runner.retry_pending_results() == 0
    assert len(runner.client.calls) == runner_mod.RESULT_RETRY_ATTEMPTS + 1
    # 退避到期后补发成功
    runner._pending_next_attempt[23] = 0.0
    assert await runner.retry_pending_results() == 1
    assert not runner._pending_path(23).exists()


async def test_failed_cannot_overwrite_pending_done(tmp_path):
    fails = [_connect_error() for _ in range(runner_mod.RESULT_RETRY_ATTEMPTS * 2)]
    runner = await _make_runner(tmp_path, fails)
    await runner._result(33, "done", data={"ok": True})
    await runner._result(33, "failed", "收尾后异常")
    saved = json.loads(runner._pending_path(33).read_text(encoding="utf-8"))
    assert saved["body"]["status"] == "done"
    assert set(_result_statuses(runner)) == {"done"}


async def test_run_task_exception_after_done_keeps_done_pending(tmp_path, monkeypatch):
    fails = [_connect_error() for _ in range(runner_mod.RESULT_RETRY_ATTEMPTS * 2)]
    runner = await _make_runner(tmp_path, fails)

    async def fake_exec(tid, payload):
        await runner._result(tid, "done", data={"status": "pushed"})
        raise RuntimeError("上报 done 之后又抛异常")

    monkeypatch.setattr(runner, "_exec_dev_task", fake_exec)
    await runner._run_task({"id": 44, "type": "dev_task", "payload": {}})
    pending = runner._load_pending_results()
    assert [(p["task_id"], p["body"]["status"]) for p in pending] == [(44, "done")]
    assert set(_result_statuses(runner)) == {"done"}


async def test_4xx_permanent_rejected_is_dropped(tmp_path):
    runner = await _make_runner(tmp_path, [FakeResponse(404, "任务不存在")])
    await runner._result(55, "done")
    assert len(runner.client.calls) == 1
    assert not runner._pending_path(55).exists()


async def test_malformed_pending_file_skipped(tmp_path):
    runner = await _make_runner(tmp_path, [FakeResponse(200)])
    d = runner._pending_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / "task-1.json").write_text("{broken", encoding="utf-8")
    runner._save_pending_result(2, {"status": "done", "error": None, "data": {}})
    assert await runner.retry_pending_results() == 1
    assert not runner._pending_path(2).exists()
    assert (d / "task-1.json").exists()  # 坏文件不阻塞其他待发结果，也不擅自删除
