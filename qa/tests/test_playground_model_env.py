"""调试台会话的模型环境：按项目下系统的模型配置注入，环境变量可覆盖。

246 上真实报错 `Model configuration is incomplete: model name (MIDSCENE_MODEL_NAME)
is required`，根因是调试会话创建时没有读取系统级模型配置。
"""

import asyncio
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.api import playground
from app.config import Settings
from app.crypto import encrypt_secret
from app.models import Project, ProjectEnvironment, ProjectSessionConfig

ENV_ID = uuid.uuid4()
PROJECT = SimpleNamespace(id=5, name="测试项目")


class _Result:
    def __init__(self, rows):
        self._rows = list(rows)

    def scalars(self):
        return iter(self._rows)


class _FakeDb:
    def __init__(
        self,
        *,
        project=PROJECT,
        system_ids=(),
        configs=(),
        env_vars=(),
        env_row=None,
        session_config=None,
    ):
        self.project = project
        self.system_ids = list(system_ids)
        self.configs = list(configs)
        self.env_vars = list(env_vars)
        self.env_row = env_row
        self.session_config = session_config

    async def get(self, model, key):
        if model is Project:
            return self.project if key == self.project.id else None
        if model is ProjectEnvironment:
            return self.env_row if self.env_row is not None and key == self.env_row.id else None
        if model is ProjectSessionConfig:
            return self.session_config
        return None

    async def execute(self, stmt):
        sql = str(stmt)
        if "dev_system" in sql and "dev_group" in sql:
            return _Result(self.system_ids)
        if "qa_system_model_configs" in sql:
            rows = [row for row in self.configs if row.system_id in self.system_ids]
            return _Result(sorted(rows, key=lambda row: row.system_id))
        if "qa_project_environment_variables" in sql:
            return _Result(self.env_vars)
        if "qa_environment_data_sources" in sql:
            return _Result([])
        raise AssertionError(f"unexpected SQL: {sql}")

    async def commit(self):
        pass


def _config(
    system_id, *, model_name="qwen-vl-max", api_key: str | None = "encrypted-api-key", **overrides
):
    values = {
        "system_id": system_id,
        "model_name": model_name,
        "model_family": None,
        "base_url": "https://llm.example/v1",
        "api_key": api_key,
        "init_config_json": None,
        "reasoning_enabled": None,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _settings(tmp_path):
    return Settings(
        runner_dir=str(tmp_path / "runner"),
        playground_pool="5831:19030",
        playground_public_host="127.0.0.1",
        browser_proxy_routes="",
        browser_proxy_options="",
        vega_secret_key="test-key",
    )


def _create_session(monkeypatch, tmp_path, db, *, environment_id=None):
    settings = _settings(tmp_path)
    monkeypatch.setattr(playground, "get_settings", lambda: settings)
    captured = {}

    async def fake_pool_states():
        return [(0, 5831, [{"id": "c1", "status": "idle", "slot": 0}])]

    async def fake_call_control(port, method, path, payload=None, timeout=60):
        captured["payload"] = payload
        return {"uiPort": 19030, "id": "c1", "token": "tok", "files": {}}

    monkeypatch.setattr(playground, "_pool_states", fake_pool_states)
    monkeypatch.setattr(playground, "_call_control", fake_call_control)
    body = playground.PlaygroundSessionIn(
        project_id=PROJECT.id,
        environment_id=environment_id,
        url="https://app.example",
    )
    request = SimpleNamespace(headers={"host": "127.0.0.1:8100"})
    person = SimpleNamespace(id=7, name="测试员")
    asyncio.run(playground.create_playground_session(body, request, person, db))
    return captured["payload"]


def test_payload_env_uses_system_model_config_and_decrypts_api_key(monkeypatch, tmp_path):
    db = _FakeDb(
        system_ids=[140],
        configs=[
            _config(
                140,
                api_key=encrypt_secret("{{SECRET_09fu6qeh}}"),
                init_config_json='{"defaultHeaders": {}}',
                reasoning_enabled=False,
            )
        ],
    )
    payload = _create_session(monkeypatch, tmp_path, db)
    assert payload["env"] == {
        "MIDSCENE_MODEL_NAME": "qwen-vl-max",
        "MIDSCENE_MODEL_BASE_URL": "https://llm.example/v1",
        "MIDSCENE_MODEL_API_KEY": "{{SECRET_09fu6qeh}}",
        "MIDSCENE_MODEL_INIT_CONFIG_JSON": '{"defaultHeaders": {}}',
        "MIDSCENE_MODEL_REASONING_ENABLED": "false",
    }


def test_payload_env_is_empty_without_system_config_or_system(monkeypatch, tmp_path):
    no_system = _FakeDb(system_ids=[], configs=[])
    assert _create_session(monkeypatch, tmp_path, no_system)["env"] == {}

    no_config = _FakeDb(system_ids=[140], configs=[])
    assert _create_session(monkeypatch, tmp_path, no_config)["env"] == {}


def test_incomplete_system_config_is_not_injected(monkeypatch, tmp_path):
    db = _FakeDb(system_ids=[140], configs=[_config(140, api_key=None)])
    assert _create_session(monkeypatch, tmp_path, db)["env"] == {}


def test_multiple_systems_pick_complete_lowest_system_id(monkeypatch, tmp_path):
    db = _FakeDb(
        system_ids=[12, 11],
        configs=[
            _config(11, model_name="partial", api_key=None),
            _config(12, model_name="full-12"),
            _config(13, model_name="not-in-project"),
        ],
    )
    payload = _create_session(monkeypatch, tmp_path, db)
    assert payload["env"]["MIDSCENE_MODEL_NAME"] == "full-12"


def test_environment_variables_override_system_model_config(monkeypatch, tmp_path):
    env_row = SimpleNamespace(id=ENV_ID, project_id=PROJECT.id, base_url=None)
    db = _FakeDb(
        system_ids=[140],
        configs=[_config(140, reasoning_enabled=True)],
        env_row=env_row,
        env_vars=[
            SimpleNamespace(key="MIDSCENE_MODEL_NAME", value="env-model", is_secret=False),
            SimpleNamespace(key="MIDSCENE_MODEL_REASONING_ENABLED", value="false", is_secret=False),
            SimpleNamespace(key="FOO", value="bar", is_secret=False),
        ],
    )
    payload = _create_session(monkeypatch, tmp_path, db, environment_id=ENV_ID)
    env = payload["env"]
    assert env["MIDSCENE_MODEL_NAME"] == "env-model"
    assert env["MIDSCENE_MODEL_BASE_URL"] == "https://llm.example/v1"
    assert env["MIDSCENE_MODEL_REASONING_ENABLED"] == "false"
    assert "FOO" not in env


def test_environment_variables_pass_through_without_system_config(monkeypatch, tmp_path):
    env_row = SimpleNamespace(id=ENV_ID, project_id=PROJECT.id, base_url=None)
    db = _FakeDb(
        system_ids=[],
        env_row=env_row,
        env_vars=[
            SimpleNamespace(key="MIDSCENE_MODEL_NAME", value="env-only", is_secret=False),
            SimpleNamespace(key="MIDSCENE_API_KEY", value="sk-env", is_secret=False),
            SimpleNamespace(key="UNRELATED", value="x", is_secret=False),
        ],
    )
    payload = _create_session(monkeypatch, tmp_path, db, environment_id=ENV_ID)
    assert payload["env"] == {
        "MIDSCENE_MODEL_NAME": "env-only",
        "MIDSCENE_API_KEY": "sk-env",
    }


def test_prepare_storage_state_passes_same_model_env_to_login_runner(monkeypatch, tmp_path):
    env_row = SimpleNamespace(
        id=ENV_ID, project_id=PROJECT.id, base_url="https://app.example"
    )
    db = _FakeDb(
        env_row=env_row,
        session_config=SimpleNamespace(enabled=True, login_case_id=1),
    )
    captured = {}

    async def fake_ensure_session(**kwargs):
        captured["runner"] = kwargs["runner"]
        return None, False, None

    monkeypatch.setattr(playground, "ensure_session", fake_ensure_session)
    settings = SimpleNamespace(
        runner_path=tmp_path, playground_session_prepare_seconds=60
    )
    model_env = {
        "MIDSCENE_MODEL_NAME": "qwen-vl-max",
        "MIDSCENE_MODEL_API_KEY": "{{SECRET_09fu6qeh}}",
    }
    result = asyncio.run(
        playground._prepare_storage_state(
            db=db,
            project=PROJECT,
            env_row=env_row,
            base_url="https://app.example",
            proxy=None,
            plain_vars={"PLAIN": "1"},
            secret_vars={"SECRET": "2"},
            model_env=model_env,
            settings=settings,
        )
    )
    assert result is None
    assert captured["runner"].model_env == model_env
