"""单元测试：加密 / LLM 解析链 / claude env / 编号 / token / octo @。"""

from __future__ import annotations

from urllib.parse import quote

from vega.auth import hash_password, parse_token, sign_token, verify_password
from vega.config import context_window_for, get_settings
from vega.crypto import decrypt, encrypt
from vega.llm import (
    LLMTarget,
    build_claude_env,
    model_for,
    normalize_auto_compact,
    resolve_llm,
    resolve_model,
    unsupported_model_message,
)
from vega.models import DevGroup, Person
from vega.octo import build_mentions


async def test_list_project_members_paginates():
    """GitLab 默认每页 20 人：不翻页的话大项目里后排成员整个从名单里消失。"""
    import httpx

    from vega.gitlab import GitlabClient

    rows = [{"id": i, "username": f"u{i}", "state": "active"} for i in range(1, 121)]
    rows.append({"id": 999, "username": "left", "state": "blocked"})
    seen: list[tuple[int, int]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        per = int(req.url.params.get("per_page", 20))
        page = int(req.url.params.get("page", 1))
        seen.append((per, page))
        return httpx.Response(200, json=rows[(page - 1) * per : page * per])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        got = await GitlabClient("https://gl.test", "t").list_project_members(c, 1)
    assert [m["username"] for m in got][-1] == "u120" and len(got) == 120  # blocked 不算人
    assert seen == [(100, 1), (100, 2)]


async def test_list_branches_and_tags_paginate():
    """系统弹窗分支下拉的数据源：分支 / tag 都要翻页取全。"""
    import httpx

    from vega.gitlab import GitlabClient

    branches = [{"name": f"b{i}"} for i in range(1, 121)]
    tags = [{"name": f"v{i}"} for i in range(1, 102)]
    seen: list[tuple[str, int, int]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        per = int(req.url.params.get("per_page", 20))
        page = int(req.url.params.get("page", 1))
        kind = "branches" if req.url.path.endswith("/repository/branches") else "tags"
        seen.append((kind, per, page))
        rows = branches if kind == "branches" else tags
        return httpx.Response(200, json=rows[(page - 1) * per : page * per])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        gl = GitlabClient("https://gl.test", "t")
        bs = await gl.list_branches(c, 7)
        ts = await gl.list_tags(c, 7)
    assert len(bs) == 120 and bs[-1]["name"] == "b120"
    assert len(ts) == 101 and ts[-1]["name"] == "v101"
    assert seen == [
        ("branches", 100, 1),
        ("branches", 100, 2),
        ("tags", 100, 1),
        ("tags", 100, 2),
    ]


def test_crypto_roundtrip():
    s = get_settings().secret_key
    assert decrypt(s, encrypt(s, "sk-abc-123")) == "sk-abc-123"
    assert encrypt(s, "") == ""
    assert encrypt(s, None) is None
    assert decrypt(s, None) is None


def test_password_hash():
    h = hash_password("secret")
    assert verify_password("secret", h)
    assert not verify_password("wrong", h)
    assert not verify_password("secret", None)


def test_token_sign_parse():
    t = sign_token(42, ttl_s=60)
    assert parse_token(t) == 42
    assert parse_token("garbage") is None
    assert parse_token(sign_token(42, ttl_s=-1)) is None  # 过期


def test_resolve_llm_chain():
    g_with = DevGroup(name="g", llm_base_url="http://group.llm/v1", llm_model="g-model", llm_effort="medium")
    p_with = Person(name="p", llm_base_url="http://person.llm/v1", llm_model="p-model", llm_effort="low")
    p_without = Person(name="p2")

    # 人员 > 组 > 默认
    assert resolve_llm(p_with, g_with).source == "person"
    assert resolve_llm(p_without, g_with).source == "group"
    assert resolve_llm(None, g_with).source == "group"
    assert resolve_llm(p_without, None).source == "default"
    # CICD/组级：person_first=False → 只看组
    assert resolve_llm(p_with, g_with, person_first=False).source == "group"

    # effort 独立按 人员 → 组 → 兜底 解析（可与 model 来源不同级）
    assert resolve_llm(p_with, g_with).effort == "low"
    assert resolve_llm(p_without, g_with).effort == "medium"
    assert resolve_llm(p_without, None).effort == get_settings().am_default_effort
    # 人员只选思考等级、不配 LLM：model 走组，effort 用人员的
    p_effort_only = Person(name="p3", llm_effort="low")
    t = resolve_llm(p_effort_only, g_with)
    assert t.source == "group" and t.effort == "low"
    # 组级分析不吃人员 effort
    assert resolve_llm(p_effort_only, g_with, person_first=False).effort == "medium"


def test_resolve_llm_auto_compact_chain():
    g_with = DevGroup(name="g", llm_base_url="http://group.llm/v1", llm_auto_compact="400000")
    p_with = Person(name="p", llm_base_url="http://person.llm/v1", llm_auto_compact="200000")
    p_without = Person(name="p2")

    # 人员 > 组 > None（None 由 build_claude_env 落全局默认）
    assert resolve_llm(p_with, g_with).auto_compact == "200000"
    assert resolve_llm(p_without, g_with).auto_compact == "400000"
    assert resolve_llm(p_without, None).auto_compact is None
    # 人员只配自动压缩、不配 LLM：model 走组，阈值用人员的
    p_compact_only = Person(name="p3", llm_auto_compact="auto")
    t = resolve_llm(p_compact_only, g_with)
    assert t.source == "group" and t.auto_compact == "auto"
    # 组级分析不吃人员配置
    assert resolve_llm(p_compact_only, g_with, person_first=False).auto_compact == "400000"


def test_normalize_auto_compact():
    import pytest

    assert normalize_auto_compact(None) is None
    assert normalize_auto_compact("") is None
    assert normalize_auto_compact("  ") is None
    assert normalize_auto_compact("auto") == "auto"
    assert normalize_auto_compact("AUTO") == "auto"
    assert normalize_auto_compact("100000") == "100000"
    assert normalize_auto_compact("400000") == "400000"
    assert normalize_auto_compact("0400000") == "400000"
    for bad in ("99999", "abc", "-1", "100.5", "100k", "99999999999999999"):
        with pytest.raises(ValueError, match="自动压缩阈值"):
            normalize_auto_compact(bad)


def test_build_claude_env():
    target = LLMTarget("http://up.llm/v1", "sk-up", "deepseek-v4.1-flash", "low", "person")
    env = build_claude_env(
        target, team_id="team-9", agent_id="agent-1", user_key="sk-mem-xxx"
    )
    assert env["ANTHROPIC_BASE_URL"].endswith("/claude-code/default")
    assert env["ANTHROPIC_API_KEY"] == "sk-mem-xxx"
    headers = env["ANTHROPIC_CUSTOM_HEADERS"].splitlines()
    assert "x-team-id: team-9" in headers
    assert "x-agent-id: agent-1" in headers
    assert "p-url: http://up.llm/v1" in headers
    assert "p-api-key: sk-up" in headers
    assert env["ANTHROPIC_MODEL"] == "deepseek-v4.1-flash"
    assert env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] == "deepseek-v4.1-flash"  # 后台调用映射也要对齐，否则 404
    assert env["VEGA_CLAUDE_EFFORT"] == "low"
    assert env["VEGA_CLAUDE_AUTOCOMPACT"] == get_settings().claude_auto_compact_tokens
    target_compact = LLMTarget(auto_compact="400000")
    env_compact = build_claude_env(target_compact, team_id=None, agent_id=None, user_key="k")
    assert env_compact["VEGA_CLAUDE_AUTOCOMPACT"] == "400000"

    # 中文 team id 不能裸进 HTTP 头（claude CLI 会拒掉非 ASCII 头直接退出 1）
    env_cn = build_claude_env(LLMTarget(), team_id="示例团队", agent_id="agt-中国", user_key="k")
    hdr = [h for h in env_cn["ANTHROPIC_CUSTOM_HEADERS"].splitlines() if h.startswith("x-team-id")][0]
    assert hdr.isascii() and f"x-team-id: {quote('示例团队')}" in hdr
    assert "CLAUDE_CODE_MAX_OUTPUT_TOKENS" in env

    # team 单独存在时不下发：proxy 会为"选专家"发 AskUserQuestion，claude -p 答不了
    env_team_only = build_claude_env(LLMTarget(), team_id="team-9", agent_id=None, user_key="k")
    assert all(
        not h.startswith(("x-team-id", "x-agent-id")) for h in env_team_only["ANTHROPIC_CUSTOM_HEADERS"].splitlines()
    )

    # 无自定义 LLM：不带 p-* 头；model/effort 落到 am 兜底（proxy 不认 claude 原生名）
    env2 = build_claude_env(LLMTarget(), team_id=None, agent_id=None, user_key="k")
    assert "p-url" not in env2["ANTHROPIC_CUSTOM_HEADERS"]
    assert env2["ANTHROPIC_MODEL"] == get_settings().am_default_model
    assert env2["VEGA_CLAUDE_EFFORT"] == get_settings().am_default_effort

    # proxy 剥 content-encoding 却转发压缩 body：必须显式要 identity，否则自定义上游
    # 一压缩 claude 就 JSON Parse error（用户侧表现为 unrecognized_model）
    assert "accept-encoding: identity" in env["ANTHROPIC_CUSTOM_HEADERS"].splitlines()


def test_context_window_per_model():
    """窗口按模型真实值下发：256K 的模型不能声明成 1M，否则撞上游 400 才发现。"""

    def win(model: str) -> str:
        env = build_claude_env(LLMTarget(model=model), team_id=None, agent_id=None, user_key="k")
        return env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"]

    assert win("qwen4-35b-a3b") == "262144"
    assert win("qwen3.8-flash-next") == "262144"
    assert win("deepseek-v4.1-flash") == "1048576"
    # 未登记模型不走 env（会回退默认模型），窗口函数本身仍保留兜底窗口
    assert win("未登记模型") == str(context_window_for(get_settings().am_default_model))
    assert context_window_for("未登记模型") == get_settings().claude_max_context_tokens


def test_unsupported_model_falls_back_and_is_rejected():
    """未登记模型：运行期回退默认（避免整轮 api_error），保存期给可读错误。"""
    assert resolve_model("workbuddy/deepseek-v4.1-flash") == get_settings().am_default_model
    assert resolve_model("deepseek-v4.1-flash") == "deepseek-v4.1-flash"
    assert resolve_model(None) == get_settings().am_default_model
    env = build_claude_env(
        LLMTarget(model="workbuddy/deepseek-v4.1-flash"), team_id=None, agent_id=None, user_key="k"
    )
    assert env["ANTHROPIC_MODEL"] == get_settings().am_default_model

    msg = unsupported_model_message("workbuddy/deepseek-v4.1-flash")
    assert msg and "workbuddy/deepseek-v4.1-flash" in msg
    assert "自定义 base_url" in msg  # 给自定义上游用户指明出路
    assert unsupported_model_message("deepseek-v4.1-flash") is None
    assert unsupported_model_message(None) is None


def test_custom_upstream_model_passthrough():
    """自定义上游（base_url 有值）：未登记模型名原样下发；平台端点仍回退默认。"""
    target = LLMTarget("http://up.llm/v1", "sk-up", "workbuddy/deepseek-v4.1-flash", None, "person")
    assert model_for(target) == "workbuddy/deepseek-v4.1-flash"
    env = build_claude_env(target, team_id=None, agent_id=None, user_key="k")
    assert env["ANTHROPIC_MODEL"] == "workbuddy/deepseek-v4.1-flash"
    assert env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] == "workbuddy/deepseek-v4.1-flash"
    # 自定义上游没填模型名仍落兜底
    assert model_for(LLMTarget("http://up.llm/v1")) == get_settings().am_default_model
    # 平台端点（无 base_url）保持旧回退语义
    assert model_for(LLMTarget(model="workbuddy/deepseek-v4.1-flash")) == get_settings().am_default_model


def test_build_claude_env_conversation_headers():
    """conversation_id 触发 proxy 全局会话直选四头；不传则完全不带（现网行为不变）。"""
    env = build_claude_env(
        LLMTarget(), team_id="team-9", agent_id="agt-1", user_key="k", conversation_id="vega-mr-1-2"
    )
    headers = env["ANTHROPIC_CUSTOM_HEADERS"].splitlines()
    assert "x-team-id: team-9" in headers
    assert "x-task-id: no-task" in headers
    assert "x-conversation-id: vega-mr-1-2" in headers

    env_none = build_claude_env(LLMTarget(), team_id=None, agent_id=None, user_key="k")
    assert all("x-conversation-id" not in h and "x-task-id" not in h for h in env_none["ANTHROPIC_CUSTOM_HEADERS"].splitlines())


async def test_numbering(db):
    from vega.models import System, Requirement
    from vega.numbering import next_requirement_code, next_task_code

    proj = System(group_id=1, gitlab_project_id=1, path="a/b", name="b", code_prefix="TEST")
    db.add(proj)
    await db.flush()
    c1 = await next_requirement_code(db, "TEST")
    req = Requirement(system_id=proj.id, code=c1, title="t")
    db.add(req)
    await db.flush()
    assert c1.startswith("REQ-TEST-")
    t1 = await next_task_code(db, req)
    db.add(__import__("vega.models", fromlist=["DevTask"]).DevTask(requirement_id=req.id, code=t1, creator_id=1))
    await db.flush()
    assert t1 == f"TASK-{c1}-1"
    assert (await next_requirement_code(db, "TEST")) != c1


async def test_runner_docs_sync(tmp_path):
    """runner 文档同步：下载原始字节落盘、防路径穿越、prompt 注入本地路径。"""
    from vega.runner import Runner

    class FakeResp:
        content = b"# doc \xe5\x8e\x9f\xe5\xa7\x8b\xe5\xad\x97\xe8\x8a\x82"

        def raise_for_status(self):
            pass

    class FakeClient:
        calls: list[str] = []

        async def get(self, path):
            self.calls.append(path)
            return FakeResp()

    r = Runner(workdir=tmp_path)
    r.client = FakeClient()
    payload = {
        "requirement_id": 9,
        "prompt": "看文档",
        "docs": [{"id": 1, "filename": "../evil/a.md"}, {"id": 2, "filename": "说明书.docx"}],
    }
    paths = await r._docs_paths(payload)
    assert len(paths) == 2 and all("req-9" in p for p in paths)
    assert ".." not in str(paths)  # 穿越被剥掉，只剩文件名
    saved = (tmp_path / "docs" / "req-9" / "a.md").read_bytes()
    assert saved.startswith(b"# doc")  # 原始字节原样落盘
    out = Runner._with_docs(payload["prompt"], paths)
    assert out.startswith("看文档\n") and "a.md" in out and "说明书.docx" in out
    assert "document skills" in out and "未预解析" in out and ".docx.txt" not in out
    assert Runner._with_docs("p", []) == "p"


def test_repo_dir_and_crg_sync(tmp_path, monkeypatch):
    """项目目录固定 vega-workspace；CRG 无图 build、有图仅在 commit 漂移时 update。"""
    import json
    from types import SimpleNamespace

    import vega.runner as runner_mod
    from vega.runner import Runner

    r = Runner(workdir=tmp_path / "home")
    assert r._repo_dir("https://git.example.cn/team/svc.git") == tmp_path / "home" / "vega-workspace" / "svc"

    repo = tmp_path / "ws" / "proj"
    repo.mkdir(parents=True)
    calls: list[str] = []
    seen: list[tuple[list[str], dict]] = []
    status = {"built_at_commit": "a", "current_sha": "a", "build_incomplete": False}

    def fake_run(cmd, **kw):
        calls.append(cmd[1])
        seen.append((cmd, kw.get("env") or {}))
        return SimpleNamespace(returncode=0, stdout=json.dumps(status) if cmd[1] == "status" else "", stderr="")

    monkeypatch.setattr(runner_mod.shutil, "which", lambda _: "/usr/bin/code-review-graph")
    monkeypatch.setattr(runner_mod.subprocess, "run", fake_run)
    r._crg_sync(repo)  # 无 graph.db → build（向量单独走 _crg_embed）
    assert calls == ["build"]
    r._crg_embed(repo)
    assert calls == ["build", "embed"]
    embed_cmd, embed_env = seen[-1]
    assert "--wait" in embed_cmd  # 另一写者持锁时等待，不静默跳过
    assert embed_env["CRG_OPENAI_BATCH_SIZE"] == "4"  # 慢嵌入服务：小批避免 120s 超时

    calls.clear()
    (repo / ".code-review-graph").mkdir()
    (repo / ".code-review-graph" / "graph.db").touch()
    r._crg_sync(repo)  # commit 一致 → 不动图
    assert calls == ["status"]

    calls.clear()
    status["current_sha"] = "b"
    r._crg_sync(repo)  # commit 漂移 → update
    assert calls == ["status", "update"]


async def test_crg_sync_bg_dedupes_embed_and_ready_logs_fallback(tmp_path, monkeypatch, caplog):
    """同仓库连发多轮只留一个 embed 任务；图缺失时 _crg_ready 明确记降级日志。"""
    import asyncio
    import logging
    import threading

    from vega.runner import Runner

    r = Runner(workdir=tmp_path / "home")
    repo = tmp_path / "ws" / "proj"
    repo.mkdir(parents=True)
    started, release = asyncio.Event(), threading.Event()
    calls = {"sync": 0, "embed": 0}

    def fake_sync(_repo):
        calls["sync"] += 1

    def fake_embed(_repo):
        calls["embed"] += 1
        started.set()
        release.wait(5)

    monkeypatch.setattr(r, "_crg_sync", fake_sync)
    monkeypatch.setattr(r, "_crg_embed", fake_embed)

    t1 = r._crg_sync_bg(repo)
    assert t1 is not None and r._crg_sync_bg(repo) is t1  # 图任务单飞
    await t1
    embed_task = r._crg_embed_tasks[str(repo)]
    await asyncio.wait_for(started.wait(), 2)
    assert r._crg_embed_bg(repo) is embed_task  # embed 单飞
    t2 = r._crg_sync_bg(repo)  # 图已完成后再来一轮：embed 仍在跑就不新起
    assert t2 is not None
    await t2
    release.set()
    await embed_task
    assert calls == {"sync": 2, "embed": 1}

    caplog.set_level(logging.WARNING, logger="vega.runner")
    (repo / ".git").mkdir()
    await r._crg_ready(repo)
    assert "降级 Grep/Read" in caplog.text and "crg 图尚未建立" in caplog.text


async def test_ensure_project_repo_resets_dirty_baseline(tmp_path, monkeypatch):
    """回归：基线里留了改动/未跟踪文件时 checkout 会 Abort，EGM 与开发任务全挂。"""
    import vega.runner as runner_mod
    from vega.runner import Runner, _git

    remote, src = tmp_path / "remote.git", tmp_path / "src"
    _git("init", "-q", "--bare", "-b", "main", str(remote))
    _git("init", "-q", "-b", "main", str(src))
    (src / "README.md").write_text("v1")
    (src / ".serena").mkdir()
    (src / ".serena" / "project.yml").write_text("tracked")
    _git("add", "-A", cwd=src)
    _git("-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "init", cwd=src)
    _git("push", "-q", str(remote), "main", cwd=src)

    monkeypatch.setattr(runner_mod.shutil, "which", lambda _: None)  # 不挂 crg-daemon / 图谱
    r = Runner(workdir=tmp_path / "home")
    payload = {"git_http_url": f"file://{remote}", "git_token": "", "default_branch": "main"}
    repo = await r._ensure_project_repo(payload)

    # serena 常驻写 .serena/，手工调试改 README、留散落文件
    (repo / "README.md").write_text("手工改")
    (repo / ".serena" / "project.yml").write_text("本地覆盖")
    (repo / "stray.txt").write_text("x")
    (repo / ".DS_Store").write_text("x")

    assert await r._ensure_project_repo(payload) == repo
    assert (repo / "README.md").read_text() == "v1"
    assert (repo / ".serena" / "project.yml").read_text() == "tracked"
    assert (repo / "stray.txt").read_text() == "x"  # 不挡路的未跟踪文件不动（-f 只覆盖冲突项）
    # MCP/系统噪声写进本地 exclude，不算基线脏；真·散落文件仍要暴露给 EGM 断言
    st = _git("status", "--porcelain", cwd=str(repo))
    assert ".DS_Store" not in st and "stray.txt" in st


def test_octo_mention_offsets():
    members = {"u1": "张三", "u2": "李四"}
    text, entities = build_mentions("MR 已就绪", members, ["u1"])
    assert text == "@张三 MR 已就绪"
    assert entities[0]["uid"] == "u1"
    assert entities[0]["offset"] == 0
    # 正文已有 @昵称 不重复补，offset 按出现位置算
    text2, e2 = build_mentions("先看 @李四 的评审", members, ["u2"])
    assert text2 == "先看 @李四 的评审"
    assert e2[0]["offset"] == _utf16("先看 ")
    # 查不到昵称的宁可不 @（不出现 uid 天书）
    text3, e3 = build_mentions("hi", {}, ["u1"])
    assert text3 == "hi" and e3 == []


def test_octo_send_wire_format(monkeypatch):
    """实测端点是 /v1/bot/sendMessage，消息体嵌 payload、content 是裸字符串（hermes 对齐）。"""
    from vega import octo as o

    monkeypatch.setattr(o, "_api_url", lambda: "https://im.test")
    monkeypatch.setattr(o, "_token", lambda: "tok")
    monkeypatch.setattr(o, "group_members", lambda g, token=None: {"u1": "张三"})
    sent: list[tuple[str, dict]] = []
    monkeypatch.setattr(o, "_post", lambda path, payload, token: sent.append((path, payload)))

    assert o.send_text("g1", "MR 已就绪", mention_uids=["u1"]) is True
    path, payload = sent[0]
    assert path == "/v1/bot/sendMessage"
    assert payload["channel_id"] == "g1" and payload["channel_type"] == 2
    inner = payload["payload"]
    assert inner["type"] == 1 and inner["content"] == "@张三 MR 已就绪"
    assert inner["mention"]["entities"][0]["uid"] == "u1"
    assert payload["client_msg_no"]


def _utf16(s: str) -> int:
    return sum(2 if ord(c) > 0xFFFF else 1 for c in s)


async def test_backup_sqlite_db_rotation():
    """备份可用且轮换：keep=1 时两次备份只剩最新一份，且是可查询的完整库。"""
    import sqlite3
    from pathlib import Path

    from vega.db import backup_sqlite_db, get_db  # noqa: F401  get_db 只为引用同模块

    p1 = await backup_sqlite_db(keep=1)
    p2 = await backup_sqlite_db(keep=1)
    assert p1 and p2 and p1 != p2
    d = Path(p2).parent
    assert not Path(p1).exists()  # 旧的被轮换删掉
    # 备份是完整可读库（person 表在、admin 在）
    with sqlite3.connect(p2) as c:
        n = c.execute("select count(*) from person").fetchone()[0]
    assert n >= 1


async def test_change_self_password(client, db):
    from conftest import login_as

    tok, person = await login_as(client, db, "pw-user", "old-pw")
    auth = {"Authorization": f"Bearer {tok}"}

    r = await client.post("/api/auth/password", json={"old": "wrong", "new": "new-pw123"}, headers=auth)
    assert r.status_code == 400  # 旧密码错 → 拒

    r = await client.post("/api/auth/password", json={"old": "old-pw", "new": "new-pw123"}, headers=auth)
    assert r.status_code == 200

    assert (
        await client.post("/api/auth/login", json={"username": "pw-user", "password": "old-pw"})
    ).status_code == 401
    r = await client.post("/api/auth/login", json={"username": "pw-user", "password": "new-pw123"})
    assert r.status_code == 200


async def test_list_nodes_naive_heartbeat(admin_client, db):
    """回归：SQLite 读回的 naive 心跳与 aware utcnow 相减曾抛 TypeError（GET /api/runner-nodes 500）。"""
    from datetime import datetime, timedelta

    from vega.models import RunnerNode

    db.add(
        RunnerNode(
            name="hb-naive-node",
            token_hash="x",
            status="online",
            # 模拟 SQLite 读回的 naive datetime（无 tzinfo），且早已超时
            last_heartbeat=datetime.utcnow() - timedelta(seconds=600),
        )
    )
    await db.commit()

    r = await admin_client.get("/api/runner-nodes")
    assert r.status_code == 200, r.text
    row = next(n for n in r.json() if n["name"] == "hb-naive-node")
    assert row["status"] == "offline"


async def test_list_nodes_running_by_type(admin_client, db):
    """GET /api/runner-nodes 按任务类型汇总运行中的 Claude 进程（running_by_type）。"""
    from vega.models import RunnerNode, RunnerTask, utcnow

    node = RunnerNode(name="cloud-a", token_hash="x", status="online", last_heartbeat=utcnow())
    idle = RunnerNode(name="cloud-idle", token_hash="x", status="online", last_heartbeat=utcnow())
    db.add_all([node, idle])
    await db.flush()
    db.add_all(
        [
            RunnerTask(type="plan_turn", payload={}, status="running", runner_id=node.id),
            RunnerTask(type="dev_task", payload={}, status="claimed", runner_id=node.id),
            RunnerTask(type="mr_review", payload={}, status="running", runner_id=node.id),
            RunnerTask(type="egm_review", payload={}, status="claimed", runner_id=node.id),
            # 非运行态不计入
            RunnerTask(type="dev_task", payload={}, status="done", runner_id=node.id),
            RunnerTask(type="dev_task", payload={}, status="queued", runner_id=node.id),
        ]
    )
    await db.commit()

    r = await admin_client.get("/api/runner-nodes")
    assert r.status_code == 200, r.text
    rows = {n["name"]: n for n in r.json()}
    row = rows["cloud-a"]
    assert row["running_tasks"] == 4
    assert row["running_by_type"] == {
        "dev_task": 1,
        "egm_review": 1,
        "mr_review": 1,
        "plan_turn": 1,
    }
    assert rows["cloud-idle"]["running_tasks"] == 0
    assert rows["cloud-idle"]["running_by_type"] == {}


async def test_run_claude_parses_huge_single_line(tmp_path, monkeypatch):
    """Read 图片的工具结果是单行超长 base64：默认 64KiB 行上限会 ValueError 打断整轮。"""
    import sys

    stub = tmp_path / "claude-big"
    stub.write_text(
        f"#!{sys.executable}\n"
        "import json\n"
        "print(json.dumps({'type': 'user', 'message': {'content': [{'type': 'tool_result', "
        "'tool_use_id': 't1', 'content': 'x' * 200000}]}}), flush=True)\n"
        "print(json.dumps({'type': 'result', 'result': 'ok', 'is_error': False}), flush=True)\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    monkeypatch.setattr(get_settings(), "claude_bin", str(stub))

    from vega.claude import run_claude

    evts = [e async for e in run_claude([], {}, prompt="hi")]
    assert evts[0]["kind"] == "tool_result" and evts[0]["content"].startswith("xxx")
    assert len(evts[0]["content"]) < 10_000  # 入库前仍按 8k 截断
    assert evts[1]["kind"] == "result" and evts[1]["text"] == "ok"


async def test_run_claude_nonzero_exit_after_success_result(tmp_path, monkeypatch):
    """CLI 偶发收尾崩溃：result 已成功产出时退出码非 0 不再判失败，无成功 result 仍报错。"""
    import sys

    from vega.claude import ClaudeError, run_claude

    stub = tmp_path / "claude-rc255"
    stub.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "print(json.dumps({'type': 'result', 'subtype': 'success', 'result': '答', "
        "'is_error': False}), flush=True)\n"
        "sys.exit(255)\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    monkeypatch.setattr(get_settings(), "claude_bin", str(stub))
    evts = [e async for e in run_claude([], {}, prompt="hi")]
    # 末尾还会跟一条 timing 拆解，成功判定只看 result
    assert any(e["kind"] == "result" and e["text"] == "答" for e in evts)

    fail = tmp_path / "claude-rc1"
    fail.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "print(json.dumps({'type': 'result', 'subtype': 'error_during_execution', "
        "'result': '', 'is_error': True}), flush=True)\n"
        "sys.exit(1)\n",
        encoding="utf-8",
    )
    fail.chmod(0o755)
    monkeypatch.setattr(get_settings(), "claude_bin", str(fail))
    try:
        [e async for e in run_claude([], {}, prompt="hi")]
    except ClaudeError as e:
        assert "退出码 1" in str(e)
    else:
        raise AssertionError("expected ClaudeError")


async def test_run_claude_partial_deltas(tmp_path, monkeypatch):
    """partial 模式：增量帧逐条产出，整块事件带 streamed 标记供直播去重。"""
    import sys

    stub = tmp_path / "claude-partial"
    stub.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "assert '--include-partial-messages' in sys.argv, sys.argv\n"
        "def out(x): print(json.dumps(x), flush=True)\n"
        "out({'type': 'stream_event', 'event': {'type': 'message_start', 'message': {}}})\n"
        "out({'type': 'stream_event', 'event': {'type': 'content_block_delta', "
        "'delta': {'type': 'thinking_delta', 'thinking': '想'}}})\n"
        "out({'type': 'stream_event', 'event': {'type': 'content_block_delta', "
        "'delta': {'type': 'thinking_delta', 'thinking': '一下'}}})\n"
        "out({'type': 'stream_event', 'event': {'type': 'content_block_delta', "
        "'delta': {'type': 'text_delta', 'text': '答'}}})\n"
        "out({'type': 'assistant', 'message': {'content': ["
        "{'type': 'thinking', 'thinking': '想一下'}, {'type': 'text', 'text': '答'}]}})\n"
        "out({'type': 'stream_event', 'event': {'type': 'message_stop'}})\n"
        "out({'type': 'result', 'result': '答', 'is_error': False})\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    monkeypatch.setattr(get_settings(), "claude_bin", str(stub))

    from vega.claude import run_claude

    evts = [e async for e in run_claude([], {}, prompt="hi", partial=True)]
    assert [e["kind"] for e in evts] == [
        "thinking_delta",
        "thinking_delta",
        "text_delta",
        "thinking",
        "text",
        "result",
        "timing",
    ]
    assert evts[0]["text"] == "想" and evts[1]["text"] == "一下"
    assert evts[2]["text"] == "答"
    # 整块事件仍然产出（回放落库用），流式标记让直播端跳过
    assert evts[3]["text"] == "想一下" and evts[3]["streamed"] is True
    assert evts[4]["text"] == "答" and evts[4]["streamed"] is True


async def test_run_claude_emits_usage_before_result(tmp_path, monkeypatch):
    """上下文环要的用量：取最后一次 message_start 的 input/缓存，message_delta 补 output。"""
    import sys

    stub = tmp_path / "claude-usage"
    stub.write_text(
        f"#!{sys.executable}\n"
        "import json\n"
        "def out(x): print(json.dumps(x), flush=True)\n"
        "out({'type': 'stream_event', 'event': {'type': 'message_start', 'message': "
        "{'usage': {'input_tokens': 100, 'cache_read_input_tokens': 2000, "
        "'cache_creation_input_tokens': 30, 'output_tokens': 1}}}})\n"
        "out({'type': 'stream_event', 'event': {'type': 'message_delta', "
        "'usage': {'output_tokens': 456}}})\n"
        "out({'type': 'result', 'result': 'ok', 'is_error': False})\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    monkeypatch.setattr(get_settings(), "claude_bin", str(stub))

    from vega.claude import run_claude

    evts = [e async for e in run_claude([], {}, prompt="hi", partial=True)]
    assert [e["kind"] for e in evts] == ["usage", "result", "timing"]
    assert evts[0]["usage"] == {"input": 100, "cache_read": 2000, "cache_create": 30, "output": 456}
    assert evts[0]["window"] == get_settings().claude_max_context_tokens
    assert evts[0]["parent"] == ""


async def test_run_claude_prefers_result_usage(tmp_path, monkeypatch):
    """result.usage 是上游原文，message_start 是 CLI 本地估算（cache 恒 0）：以 result 为准。"""
    import sys

    stub = tmp_path / "claude-usage-result"
    stub.write_text(
        f"#!{sys.executable}\n"
        "import json\n"
        "def out(x): print(json.dumps(x), flush=True)\n"
        "out({'type': 'stream_event', 'event': {'type': 'message_start', 'message': "
        "{'usage': {'input_tokens': 29826, 'cache_read_input_tokens': 0, "
        "'cache_creation_input_tokens': 0, 'output_tokens': 1}}}})\n"
        "out({'type': 'result', 'result': 'ok', 'is_error': False, 'subtype': 'success', "
        "'usage': {'input_tokens': 590, 'cache_read_input_tokens': 15488, "
        "'cache_creation_input_tokens': 0, 'output_tokens': 3}})\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    monkeypatch.setattr(get_settings(), "claude_bin", str(stub))

    from vega.claude import run_claude

    evts = [e async for e in run_claude([], {}, prompt="hi", partial=True)]
    assert evts[0]["usage"] == {"input": 590, "cache_read": 15488, "cache_create": 0, "output": 3}
    timing = evts[-1]["timing"]
    assert timing["usage_result"]["cache_read"] == 15488
    assert timing["usage"]["input"] == 29826


async def test_run_claude_result_usage_beats_full_message_delta(tmp_path, monkeypatch):
    """代理在 message_delta 给了完整用量，但 result.usage 是上游原文：仍以 result 为准。"""
    import sys

    stub = tmp_path / "claude-usage-result-vs-delta"
    stub.write_text(
        f"#!{sys.executable}\n"
        "import json\n"
        "def out(x): print(json.dumps(x), flush=True)\n"
        "out({'type': 'stream_event', 'event': {'type': 'message_start', 'message': "
        "{'usage': {'input_tokens': 29826, 'cache_read_input_tokens': 0, "
        "'cache_creation_input_tokens': 0, 'output_tokens': 1}}}})\n"
        "out({'type': 'stream_event', 'event': {'type': 'message_delta', 'usage': "
        "{'input_tokens': 44, 'output_tokens': 15, 'cache_creation_input_tokens': 0, "
        "'cache_read_input_tokens': 11968}}})\n"
        "out({'type': 'result', 'result': 'ok', 'is_error': False, 'subtype': 'success', "
        "'usage': {'input_tokens': 590, 'cache_read_input_tokens': 15488, "
        "'cache_creation_input_tokens': 0, 'output_tokens': 3}})\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    monkeypatch.setattr(get_settings(), "claude_bin", str(stub))

    from vega.claude import run_claude

    evts = [e async for e in run_claude([], {}, prompt="hi", partial=True)]
    usage_evt = next(e for e in evts if e["kind"] == "usage")
    assert usage_evt["usage"] == {"input": 590, "cache_read": 15488, "cache_create": 0, "output": 3}


async def test_run_claude_usage_falls_back_to_message_delta(tmp_path, monkeypatch):
    """result.usage 缺失（开发任务等）时，用 message_delta 的完整用量。"""
    import sys

    stub = tmp_path / "claude-usage-delta"
    stub.write_text(
        f"#!{sys.executable}\n"
        "import json\n"
        "def out(x): print(json.dumps(x), flush=True)\n"
        "out({'type': 'stream_event', 'event': {'type': 'message_start', 'message': "
        "{'usage': {'input_tokens': 0, 'cache_read_input_tokens': 0, "
        "'cache_creation_input_tokens': 0, 'output_tokens': 0}}}})\n"
        "out({'type': 'stream_event', 'event': {'type': 'message_delta', 'usage': "
        "{'input_tokens': 44, 'output_tokens': 15, 'cache_creation_input_tokens': 0, "
        "'cache_read_input_tokens': 11968}}})\n"
        "out({'type': 'result', 'result': 'ok', 'is_error': False, 'usage': {}})\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    monkeypatch.setattr(get_settings(), "claude_bin", str(stub))

    from vega.claude import run_claude

    evts = [e async for e in run_claude([], {}, prompt="hi", partial=True)]
    usage_evt = next(e for e in evts if e["kind"] == "usage")
    assert usage_evt["usage"] == {"input": 44, "cache_read": 11968, "cache_create": 0, "output": 15}


async def test_run_claude_usage_falls_back_to_message_start(tmp_path, monkeypatch):
    """message_delta 不带 input/缓存时，保留 message_start 的值。"""
    import sys

    stub = tmp_path / "claude-usage-start"
    stub.write_text(
        f"#!{sys.executable}\n"
        "import json\n"
        "def out(x): print(json.dumps(x), flush=True)\n"
        "out({'type': 'stream_event', 'event': {'type': 'message_start', 'message': "
        "{'usage': {'input_tokens': 100, 'cache_read_input_tokens': 2000, "
        "'cache_creation_input_tokens': 30, 'output_tokens': 1}}}})\n"
        "out({'type': 'stream_event', 'event': {'type': 'message_delta', "
        "'usage': {'output_tokens': 456}}})\n"
        "out({'type': 'result', 'result': 'ok', 'is_error': False, 'usage': {}})\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    monkeypatch.setattr(get_settings(), "claude_bin", str(stub))

    from vega.claude import run_claude

    evts = [e async for e in run_claude([], {}, prompt="hi", partial=True)]
    usage_evt = next(e for e in evts if e["kind"] == "usage")
    assert usage_evt["usage"] == {"input": 100, "cache_read": 2000, "cache_create": 30, "output": 456}


async def test_run_claude_usage_falls_back_to_result(tmp_path, monkeypatch):
    """partial 流没有任何计数时，退回 result.usage。"""
    import sys

    stub = tmp_path / "claude-usage-result-only"
    stub.write_text(
        f"#!{sys.executable}\n"
        "import json\n"
        "def out(x): print(json.dumps(x), flush=True)\n"
        "out({'type': 'stream_event', 'event': {'type': 'message_start', 'message': "
        "{'usage': {'input_tokens': 0, 'cache_read_input_tokens': 0, "
        "'cache_creation_input_tokens': 0, 'output_tokens': 0}}}})\n"
        "out({'type': 'result', 'result': 'ok', 'is_error': False, 'usage': "
        "{'input_tokens': 44, 'cache_read_input_tokens': 11968, "
        "'cache_creation_input_tokens': 0, 'output_tokens': 15}})\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    monkeypatch.setattr(get_settings(), "claude_bin", str(stub))

    from vega.claude import run_claude

    evts = [e async for e in run_claude([], {}, prompt="hi", partial=True)]
    usage_evt = next(e for e in evts if e["kind"] == "usage")
    assert usage_evt["usage"] == {"input": 44, "cache_read": 11968, "cache_create": 0, "output": 15}


async def test_run_claude_debug_usage_logs_three_frames(tmp_path, monkeypatch, caplog):
    """VEGA_DEBUG_USAGE=1 时打三条 usage 原始帧；默认关闭。"""
    import json
    import logging
    import sys

    stub = tmp_path / "claude-usage-log"
    stub.write_text(
        f"#!{sys.executable}\n"
        "import json\n"
        "def out(x): print(json.dumps(x), flush=True)\n"
        "out({'type': 'stream_event', 'event': {'type': 'message_start', 'message': "
        "{'usage': {'input_tokens': 0}}}})\n"
        "out({'type': 'stream_event', 'event': {'type': 'message_delta', "
        "'usage': {'input_tokens': 44, 'output_tokens': 15}}})\n"
        "out({'type': 'result', 'result': 'ok', 'is_error': False, "
        "'usage': {'input_tokens': 44}})\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    monkeypatch.setattr(get_settings(), "claude_bin", str(stub))

    from vega.claude import run_claude

    monkeypatch.setenv("VEGA_DEBUG_USAGE", "1")
    with caplog.at_level(logging.INFO, logger="vega.claude"):
        [e async for e in run_claude([], {}, prompt="hi", partial=True)]
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("usage.")]
    assert [x.split()[0] for x in lines] == ["usage.message_start", "usage.message_delta", "usage.result"]
    # 只打 usage 字段，不带正文
    for x in lines:
        assert set(json.loads(x.split(" ", 1)[1])) <= {
            "input_tokens",
            "output_tokens",
            "cache_creation_input_tokens",
            "cache_read_input_tokens",
        }

    monkeypatch.delenv("VEGA_DEBUG_USAGE")
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="vega.claude"):
        [e async for e in run_claude([], {}, prompt="hi", partial=True)]
    assert not [r for r in caplog.records if r.getMessage().startswith("usage.")]


async def test_run_claude_sets_autocompact_auto(monkeypatch):
    """自动压缩交给 CLI（auto），按模型真实窗口自行决定。"""
    from vega import claude as claude_mod
    from vega.config import get_settings

    class _Lines:
        def __aiter__(self):
            return self

        async def __anext__(self):
            raise StopAsyncIteration

    class _Proc:
        stdout = _Lines()
        stderr = None
        returncode = 0

        async def wait(self):
            return 0

    seen: dict = {}

    async def fake_exec(*argv, **kw):
        seen["argv"] = list(argv)
        return _Proc()

    monkeypatch.setattr(claude_mod.asyncio, "create_subprocess_exec", fake_exec)
    [e async for e in claude_mod.run_claude(["--x"], {"VEGA_CLAUDE_EFFORT": "high"}, prompt="p")]

    argv = seen["argv"]
    assert argv[argv.index("--autocompact") + 1] == str(get_settings().claude_auto_compact_tokens)


async def test_run_claude_uses_resolved_autocompact(monkeypatch):
    """人员/组配置的自动压缩阈值随 claude_env 下发，组装 --autocompact 且不泄漏进子进程 env。"""
    from vega import claude as claude_mod

    class _Lines:
        def __aiter__(self):
            return self

        async def __anext__(self):
            raise StopAsyncIteration

    class _Proc:
        stdout = _Lines()
        stderr = None
        returncode = 0

        async def wait(self):
            return 0

    seen: dict = {}

    async def fake_exec(*argv, **kw):
        seen["argv"] = list(argv)
        seen["env"] = kw.get("env") or {}
        return _Proc()

    monkeypatch.setattr(claude_mod.asyncio, "create_subprocess_exec", fake_exec)
    env_extra = {"VEGA_CLAUDE_AUTOCOMPACT": "400000", "VEGA_CLAUDE_EFFORT": "high"}
    [e async for e in claude_mod.run_claude([], env_extra, prompt="p")]

    argv = seen["argv"]
    assert argv[argv.index("--autocompact") + 1] == "400000"
    assert argv[argv.index("--effort") + 1] == "high"
    assert "VEGA_CLAUDE_AUTOCOMPACT" not in seen["env"]
    assert "VEGA_CLAUDE_EFFORT" not in seen["env"]
    assert env_extra == {"VEGA_CLAUDE_AUTOCOMPACT": "400000", "VEGA_CLAUDE_EFFORT": "high"}  # 原始 dict 不被改


async def test_run_claude_omits_effort_when_unset(monkeypatch):
    """effort 为空时不下发 --effort，让各模型用自己的默认思考强度。"""
    from vega import claude as claude_mod

    class _Lines:
        def __aiter__(self):
            return self

        async def __anext__(self):
            raise StopAsyncIteration

    class _Proc:
        stdout = _Lines()
        stderr = None
        returncode = 0

        async def wait(self):
            return 0

    seen: dict = {}

    async def fake_exec(*argv, **kw):
        seen["argv"] = list(argv)
        return _Proc()

    monkeypatch.setattr(claude_mod.asyncio, "create_subprocess_exec", fake_exec)
    [e async for e in claude_mod.run_claude([], {"VEGA_CLAUDE_EFFORT": ""}, prompt="p")]

    assert "--effort" not in seen["argv"]


async def test_run_claude_reports_timing(tmp_path, monkeypatch):
    """每轮收尾给一条 timing（冷启动/首字/生成分段），调优对比与线上排障都靠它。"""
    import sys

    stub = tmp_path / "claude-timing"
    stub.write_text(
        f"#!{sys.executable}\n"
        "import json\n"
        "def out(x): print(json.dumps(x), flush=True)\n"
        "out({'type': 'system', 'subtype': 'init', 'model': 'm1', "
        "'mcp_servers': [{'name': 'code-review-graph'}], 'tools': ['Read', 'Grep']})\n"
        "out({'type': 'assistant', 'message': {'content': ["
        "{'type': 'tool_use', 'name': 'Read', 'input': {}, 'id': 't1'}]}})\n"
        "out({'type': 'result', 'subtype': 'success', 'result': '答', 'is_error': False})\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    monkeypatch.setattr(get_settings(), "claude_bin", str(stub))

    from vega.claude import run_claude

    evts = [e async for e in run_claude([], {}, prompt="hi")]
    timing = next(e["timing"] for e in evts if e["kind"] == "timing")
    assert timing["model"] == "m1" and timing["mcp"] == 1 and timing["tools"] == 2
    assert timing["tool_calls"] == 1
    for k in ("exec", "boot", "ttft", "run", "total"):
        assert timing[k] >= 0
    assert timing["total"] >= timing["boot"]
