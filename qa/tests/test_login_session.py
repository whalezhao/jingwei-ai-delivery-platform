"""环境级登录会话：缓存复用、过期刷新、执行入口参数与 staging storageState。"""

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from app.models import (
    ProjectEnvironment,
    ProjectSessionConfig,
    ProjectSessionState,
    TestCase,
)
from app.runner import session as session_mod
from app.runner import staging
from app.session_prepare import ensure_session

BASE_URL = "https://portal.example.test"


class _Result:
    def __init__(self, row):
        self._row = row

    def scalar_one_or_none(self):
        return self._row


class _FakeDb:
    def __init__(self, *, config, login_case, check_case=None, state=None, version=None):
        self.config = config
        self.cases = {login_case.id: login_case}
        if check_case is not None:
            self.cases[check_case.id] = check_case
        self.state = state
        self.version = version
        self.added: list[object] = []
        self.flushes = 0

    async def get(self, model, key):
        if model is ProjectSessionConfig:
            return self.config if key == self.config.environment_id else None
        if model is TestCase:
            return self.cases.get(key)
        return None

    async def execute(self, stmt):
        sql = str(stmt)
        if "qa_test_case_versions" in sql:
            return _Result(self.version)
        if "qa_project_session_states" in sql:
            return _Result(self.state)
        raise AssertionError(f"unexpected SQL: {sql}")

    def add(self, obj):
        self.added.append(obj)
        if isinstance(obj, ProjectSessionState):
            self.state = obj

    async def flush(self):
        self.flushes += 1


def _env():
    return ProjectEnvironment(
        id=uuid.uuid4(),
        project_id=7,
        name="测试",
        code="test",
        base_url=BASE_URL,
    )


def _config(env_row, login_case, check_case=None):
    return ProjectSessionConfig(
        environment_id=env_row.id,
        project_id=env_row.project_id,
        login_case_id=login_case.id,
        check_case_id=check_case.id if check_case else None,
        enabled=True,
        ttl_seconds=1800,
    )


def _case(name):
    return SimpleNamespace(id=uuid.uuid4(), name=name, yaml_content="cases: []")


def _write_state(cache_path: Path):
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps({"cookies": [], "origins": []}), encoding="utf-8")


def _valid_state(env_row, login_case, version, cache_path: Path, *, checked_ago=0):
    now = datetime.now(UTC)
    return ProjectSessionState(
        id=1,
        project_id=env_row.project_id,
        environment_id=env_row.id,
        login_case_id=login_case.id,
        login_case_version_id=version.id,
        storage_path=session_mod.storage_relative_path(env_row.project_id, env_row.id),
        base_url_hash=session_mod.base_url_hash(BASE_URL),
        refreshed_at=now - timedelta(seconds=10),
        last_used_at=now - timedelta(seconds=10),
        last_checked_at=now - timedelta(seconds=checked_ago),
        last_error=None,
    )


def test_valid_cache_is_reused_without_running_login(tmp_path):
    env_row = _env()
    login = _case("登录")
    version = SimpleNamespace(id=uuid.uuid4())
    cache_path = session_mod.storage_state_path(tmp_path, env_row.project_id, env_row.id)
    _write_state(cache_path)
    state = _valid_state(env_row, login, version, cache_path)
    db = _FakeDb(
        config=_config(env_row, login), login_case=login, state=state, version=version
    )
    calls = []

    async def runner(**kwargs):
        calls.append(kwargs)
        return True, None

    path, refreshed, error = asyncio.run(
        ensure_session(
            db=db,
            project_id=env_row.project_id,
            env_row=env_row,
            base_url=BASE_URL,
            runner=runner,
            runner_root=tmp_path,
        )
    )
    assert (path, refreshed, error) == (cache_path, False, None)
    assert calls == []
    assert state.last_error is None


def test_expired_cache_runs_login_and_writes_storage_state(tmp_path):
    env_row = _env()
    login = _case("登录")
    version = SimpleNamespace(id=uuid.uuid4())
    cache_path = session_mod.storage_state_path(tmp_path, env_row.project_id, env_row.id)
    _write_state(cache_path)
    state = _valid_state(env_row, login, version, cache_path)
    state.refreshed_at = datetime.now(UTC) - timedelta(hours=2)
    db = _FakeDb(
        config=_config(env_row, login), login_case=login, state=state, version=version
    )
    calls = []

    async def runner(*, case, session_state, save_path):
        calls.append((case, session_state, save_path))
        save_path.write_text(
            json.dumps({"cookies": [{"name": "sid"}], "origins": []}), encoding="utf-8"
        )
        return True, None

    path, refreshed, error = asyncio.run(
        ensure_session(
            db=db,
            project_id=env_row.project_id,
            env_row=env_row,
            base_url=BASE_URL,
            runner=runner,
            runner_root=tmp_path,
        )
    )
    assert (path, refreshed, error) == (cache_path, True, None)
    assert len(calls) == 1
    case, session_state, save_path = calls[0]
    assert case is login
    assert session_state is None
    assert save_path is not None and save_path != cache_path
    assert json.loads(cache_path.read_text(encoding="utf-8"))["cookies"] == [
        {"name": "sid"}
    ]
    assert state.last_error is None


def test_stale_check_runs_check_case_with_cached_state(tmp_path):
    env_row = _env()
    login = _case("登录")
    check = _case("检查")
    version = SimpleNamespace(id=uuid.uuid4())
    cache_path = session_mod.storage_state_path(tmp_path, env_row.project_id, env_row.id)
    _write_state(cache_path)
    state = _valid_state(env_row, login, version, cache_path, checked_ago=600)
    db = _FakeDb(
        config=_config(env_row, login, check),
        login_case=login,
        check_case=check,
        state=state,
        version=version,
    )
    calls = []

    async def runner(*, case, session_state, save_path):
        calls.append((case, session_state, save_path))
        return True, None

    path, refreshed, error = asyncio.run(
        ensure_session(
            db=db,
            project_id=env_row.project_id,
            env_row=env_row,
            base_url=BASE_URL,
            runner=runner,
            runner_root=tmp_path,
        )
    )
    assert (path, refreshed, error) == (cache_path, False, None)
    assert len(calls) == 1
    assert calls[0] == (check, cache_path, None)


def test_failed_login_returns_error_and_no_cache(tmp_path):
    env_row = _env()
    login = _case("登录")
    version = SimpleNamespace(id=uuid.uuid4())
    db = _FakeDb(config=_config(env_row, login), login_case=login, version=version)

    async def runner(*, case, session_state, save_path):
        return False, "账号密码错误"

    path, refreshed, error = asyncio.run(
        ensure_session(
            db=db,
            project_id=env_row.project_id,
            env_row=env_row,
            base_url=BASE_URL,
            runner=runner,
            runner_root=tmp_path,
        )
    )
    assert path is None
    assert refreshed is False
    assert error == "账号密码错误"
    assert db.state is not None and db.state.last_error == "账号密码错误"
    cache_path = session_mod.storage_state_path(tmp_path, env_row.project_id, env_row.id)
    assert not cache_path.exists()


def test_disabled_config_is_noop(tmp_path):
    env_row = _env()
    login = _case("登录")
    config = _config(env_row, login)
    config.enabled = False
    db = _FakeDb(config=config, login_case=login)
    called = []

    async def runner(**kwargs):
        called.append(kwargs)
        return True, None

    result = asyncio.run(
        ensure_session(
            db=db,
            project_id=env_row.project_id,
            env_row=env_row,
            base_url=BASE_URL,
            runner=runner,
            runner_root=tmp_path,
        )
    )
    assert result == (None, False, None)
    assert called == []


def test_render_config_loads_storage_state_at_browser_context_level():
    config = staging.render_config(
        run_id=uuid.uuid4(),
        include_glob="cases/*.yaml",
        retry=0,
        tag_include=[],
        tag_exclude=[],
        base_url=BASE_URL,
        timeout_ms=1000,
    )
    assert "import fs from 'node:fs';" in config
    assert "browser.newContext({" in config
    assert "storageState: statePath" in config
    assert "browserContext.newPage()" in config
    assert "browser.newPage" not in config
    assert "QA_SESSION_STATE" in config
    assert "QA_SESSION_SAVE_PATH" in config
    assert "browserContext.storageState({ path: savePath })" in config
    assert "QA_PROXY_SERVER" in config


def test_build_env_injects_and_clears_session_env(tmp_path, monkeypatch):
    from app.runner.env import build_env

    staged = staging.stage(
        runner_root=tmp_path,
        run_id=uuid.uuid4(),
        cases=[(uuid.uuid4(), "cases: []\n")],
        base_url=BASE_URL,
        retry=0,
        timeout_ms=1000,
    )
    state = tmp_path / "storage.json"
    save = tmp_path / "out.json"
    env = build_env(
        {},
        staged,
        tmp_path,
        system_id=42,
        session_state=state,
        session_save_path=save,
        proxy_url="http://proxy.example:8080",
        base_url=BASE_URL,
    )
    assert env["QA_SESSION_STATE"] == str(state)
    assert env["QA_SESSION_SAVE_PATH"] == str(save)
    assert env["QA_PROXY_SERVER"] == "http://proxy.example:8080"
    assert env["QA_BASE_URL"] == BASE_URL
    assert env["QA_CACHE_DIR"] == str(tmp_path / "midscene_run" / "cache" / "42")

    monkeypatch.setenv("QA_SESSION_STATE", "/old/state.json")
    env2 = build_env({}, staged, tmp_path, system_id=42)
    assert "QA_SESSION_STATE" not in env2
    assert "QA_SESSION_SAVE_PATH" not in env2
    assert "QA_PROXY_SERVER" not in env2


def test_session_exec_passes_storage_state_env_to_executor(tmp_path, monkeypatch):
    from app.runner import execute as exec_mod
    from app.runner import session_exec

    case = SimpleNamespace(id=uuid.uuid4(), yaml_content="cases: []\n")
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"cookies": []}), encoding="utf-8")
    save_path = tmp_path / "save.json"
    captured = {}

    async def fake_execute(*, runner_root, staged, env, timeout_ms, poll_cancel=None):
        captured.update(env=env, timeout_ms=timeout_ms, staged=staged)
        Path(env["QA_SESSION_SAVE_PATH"]).write_text(
            json.dumps({"cookies": [{"name": "sid"}]}), encoding="utf-8"
        )
        return exec_mod.ExecOutcome(exit_code=0, stdout_tail="")

    monkeypatch.setattr(exec_mod, "execute", fake_execute)
    monkeypatch.setattr(
        session_exec.parsers,
        "parse_summary",
        lambda result_dir: SimpleNamespace(
            failed=0,
            total=1,
            errors=[],
            collection_errors=0,
            collection_error_messages=[],
            midscene_status="passed",
            exit_code=0,
        ),
    )
    ok, error = asyncio.run(
        session_exec.run_session_case(
            case=case,
            runner_root=tmp_path,
            runner_env={},
            system_overrides={"MIDSCENE_MODEL_NAME": "m"},
            secret_vars={"PASSWORD": "x"},
            variables={"BASE_URL": BASE_URL},
            base_url=BASE_URL,
            system_id=42,
            case_timeout_ms=60_000,
            cache=True,
            session_state=state,
            save_path=save_path,
            execute_timeout_ms=30_000,
        )
    )
    assert (ok, error) == (True, None)
    env = captured["env"]
    assert env["QA_SESSION_STATE"] == str(state)
    assert env["QA_SESSION_SAVE_PATH"] == str(save_path)
    assert env["MIDSCENE_MODEL_NAME"] == "m"
    assert env["PASSWORD"] == "x"
    assert env["QA_BASE_URL"] == BASE_URL
    assert captured["timeout_ms"] == 30_000
    assert not captured["staged"].work_dir.exists()


def test_session_cli_runs_case_and_returns_storage_state(tmp_path, monkeypatch):
    from app.runner import session_cli

    save_path = tmp_path / "storage-out.json"
    captured = {}

    async def fake_run(**kwargs):
        captured.update(kwargs)
        save_path.write_text(json.dumps({"cookies": [{"name": "sid"}]}), encoding="utf-8")
        return True, None

    monkeypatch.setattr(session_cli.staging, "load_runner_env", lambda root: {})
    monkeypatch.setattr(session_cli.session_exec, "run_session_case", fake_run)
    result = asyncio.run(
        session_cli._run(
            {
                "caseYaml": "cases: []\n",
                "projectId": "7",
                "baseUrl": BASE_URL,
                "savePath": str(save_path),
                "wantStorage": True,
                "timeoutMs": 60_000,
            }
        )
    )
    assert result["ok"] is True
    assert result["error"] is None
    assert result["storageState"] == {"cookies": [{"name": "sid"}]}
    assert captured["system_id"] == 7
    assert captured["save_path"] == save_path
    assert captured["session_state"] is None
    assert captured["case_timeout_ms"] == 55_000
    assert captured["execute_timeout_ms"] == 55_000

    empty = asyncio.run(session_cli._run({"caseYaml": "  "}))
    assert empty["ok"] is False
    assert empty["error"] == "缺少登录用例内容"


def test_worker_prepare_session_forwards_runner_call_args(tmp_path, monkeypatch):
    import worker as worker_mod

    env_row = _env()
    run = SimpleNamespace(system_id=42)
    seen = {}

    async def fake_ensure_session(**kwargs):
        seen["ensure"] = kwargs
        runner = kwargs["runner"]
        seen["result"] = await runner(
            case=SimpleNamespace(id=uuid.uuid4()),
            session_state=tmp_path / "in.json",
            save_path=tmp_path / "out.json",
        )
        return tmp_path / "cache.json", True, None

    async def fake_run_session_case(**kwargs):
        seen["case"] = kwargs
        return True, None

    monkeypatch.setattr(worker_mod, "ensure_session", fake_ensure_session)
    monkeypatch.setattr(worker_mod, "run_session_case", fake_run_session_case)
    result = asyncio.run(
        worker_mod.prepare_session(
            db=object(),
            run=run,
            env_row=env_row,
            runner_root=tmp_path,
            runner_env={"A": "1"},
            system_overrides={"MIDSCENE_MODEL_NAME": "m"},
            secret_vars={"P": "x"},
            plain_vars={"BASE_URL": BASE_URL},
            base_url=BASE_URL,
            settings=SimpleNamespace(case_timeout_ms=60_000),
            cache=True,
        )
    )
    assert result == (tmp_path / "cache.json", True, None)
    assert seen["ensure"]["project_id"] == env_row.project_id
    assert seen["ensure"]["env_row"] is env_row
    assert seen["ensure"]["base_url"] == BASE_URL
    assert seen["result"] == (True, None)
    kwargs = seen["case"]
    assert kwargs["system_id"] == 42
    assert kwargs["runner_env"] == {"A": "1"}
    assert kwargs["system_overrides"] == {"MIDSCENE_MODEL_NAME": "m"}
    assert kwargs["secret_vars"] == {"P": "x"}
    assert kwargs["variables"] == {"BASE_URL": BASE_URL}
    assert kwargs["base_url"] == BASE_URL
    assert kwargs["session_state"] == tmp_path / "in.json"
    assert kwargs["save_path"] == tmp_path / "out.json"
    assert kwargs["case_timeout_ms"] == 60_000
    assert kwargs["cache"] is True
