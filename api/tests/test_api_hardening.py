"""API 健壮性回归：启动补列、422/500 错误语义、CORS、octo 异步化、groups N+1、队列退避、collect 契约。"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
import uuid
from datetime import date, timedelta

import httpx
from sqlalchemy import delete, event, select, text

from vega import octo
from vega.db import engine, sessionmaker
from vega.models import (
    DevGroup,
    GroupMember,
    GroupTechLead,
    Person,
    PersonGitlabAccount,
    RunnerTask,
)
from vega.notify import notify
from vega.queue import claim_next, enqueue

# ---------------------------------------------------------------- helpers


def _uid() -> str:
    return uuid.uuid4().hex[:8]


@contextlib.contextmanager
def _count_sql(predicate=None):
    """统计 on 同步引擎上的 SQL 语句数（aiosqlite 的 sync_engine 同样会触发事件）。"""
    counter = {"n": 0}

    def _before(conn, cursor, statement, parameters, context, executemany):
        stmt = statement.lstrip().upper()
        if predicate is None:
            if stmt.startswith("SELECT"):
                counter["n"] += 1
        elif predicate(stmt):
            counter["n"] += 1

    event.listen(engine().sync_engine, "before_cursor_execute", _before)
    try:
        yield counter
    finally:
        event.remove(engine().sync_engine, "before_cursor_execute", _before)


async def _fresh_group(db, n_members: int = 0, n_leads: int = 0) -> tuple[DevGroup, list[GroupMember]]:
    g = DevGroup(name=f"n1-{_uid()}", webhook_secret=f"whs-{_uid()}", octo_group_no="88888")
    db.add(g)
    await db.flush()
    members: list[GroupMember] = []
    for i in range(n_members):
        p = Person(name=f"成员{i}-{g.id}", gitlab_username=f"n1-{g.id}-{i}")
        db.add(p)
        await db.flush()
        acc = PersonGitlabAccount(
            person_id=p.id, base_url="http://gitlab.test", username=f"n1-{g.id}-{i}"
        )
        db.add(acc)
        await db.flush()
        gm = GroupMember(group_id=g.id, person_id=p.id, gitlab_account_id=acc.id)
        db.add(gm)
        members.append(gm)
    for i in range(n_leads):
        lead = Person(name=f"组长{i}-{g.id}", gitlab_username=f"lead-n1-{g.id}-{i}")
        db.add(lead)
        await db.flush()
        db.add(GroupTechLead(group_id=g.id, person_id=lead.id))
    await db.commit()
    return g, members


# ---------------------------------------------------------------- 1) dispatch_error 启动补列


async def test_dispatch_error_migration_is_idempotent(tmp_path):
    """老库 dev_task 缺 dispatch_error：启动迁移幂等补列，重复执行不报错。"""
    from vega.db import _migrate_dispatch_error

    eng = create_async_engine_for(tmp_path)
    async with eng.begin() as conn:
        await conn.execute(text("CREATE TABLE dev_task (id INTEGER PRIMARY KEY)"))
        await conn.run_sync(_migrate_dispatch_error)
        await conn.run_sync(_migrate_dispatch_error)
        cols = {c[1] for c in (await conn.execute(text("PRAGMA table_info(dev_task)"))).all()}
    await eng.dispose()
    assert "dispatch_error" in cols


async def test_llm_auto_compact_migration_is_idempotent(tmp_path):
    """老库 person/dev_group 缺 llm_auto_compact：启动迁移两表幂等补列。"""
    from vega.db import _migrate_llm_auto_compact

    eng = create_async_engine_for(tmp_path)
    async with eng.begin() as conn:
        await conn.execute(text("CREATE TABLE person (id INTEGER PRIMARY KEY)"))
        await conn.execute(text("CREATE TABLE dev_group (id INTEGER PRIMARY KEY)"))
        await conn.run_sync(_migrate_llm_auto_compact)
        await conn.run_sync(_migrate_llm_auto_compact)
        pcols = {c[1] for c in (await conn.execute(text("PRAGMA table_info(person)"))).all()}
        gcols = {c[1] for c in (await conn.execute(text("PRAGMA table_info(dev_group)"))).all()}
    await eng.dispose()
    assert "llm_auto_compact" in pcols and "llm_auto_compact" in gcols


async def test_system_dev_base_branch_migration_is_idempotent(tmp_path):
    """老库 dev_system 缺 dev_base_branch：启动迁移幂等补列，重复执行不报错。"""
    from vega.db import _migrate_system_dev_base_branch

    eng = create_async_engine_for(tmp_path)
    async with eng.begin() as conn:
        await conn.execute(text("CREATE TABLE dev_system (id INTEGER PRIMARY KEY)"))
        await conn.run_sync(_migrate_system_dev_base_branch)
        await conn.run_sync(_migrate_system_dev_base_branch)
        cols = {c[1] for c in (await conn.execute(text("PRAGMA table_info(dev_system)"))).all()}
    await eng.dispose()
    assert "dev_base_branch" in cols


def create_async_engine_for(tmp_path):
    from sqlalchemy.ext.asyncio import create_async_engine

    return create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/old.db")


# ---------------------------------------------------------------- 2) 422 / 500 / CORS / 日志


async def test_validation_error_detail_is_chinese_string(client, admin_client):
    r = await client.post("/api/auth/login", json={})
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert isinstance(detail, str)
    assert detail.startswith("请求参数不合法：")
    assert "username" in detail and "password" in detail

    # query 参数类型错也要可读（去掉 loc 的 query 前缀，只留字段名）
    r = await admin_client.get("/api/groups?project_id=not-a-number")
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert isinstance(detail, str) and "project_id" in detail


async def test_unhandled_error_returns_json_with_request_id(admin_client, monkeypatch, caplog):
    from vega.main import app
    from vega.routers import code_stats as router_mod

    async def boom(*a, **k):
        raise RuntimeError("boom-for-500-test")

    monkeypatch.setattr(router_mod, "aggregate", boom)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://api.test", headers=admin_client.headers
    ) as c:
        with caplog.at_level(logging.ERROR, logger="vega.error"):
            r = await c.get("/api/code-stats")
    assert r.status_code == 500
    assert r.headers["content-type"].startswith("application/json")
    body = r.json()
    assert body["detail"] == "服务器内部错误，请稍后重试"
    assert body["request_id"] and body["request_id"] in caplog.text
    assert "boom-for-500-test" in caplog.text


async def test_http_exception_still_returns_its_own_detail(admin_client):
    r = await admin_client.get("/api/groups/987654321/members")
    assert r.status_code == 404
    assert r.json()["detail"] == "研发组不存在"


def test_httpx_logger_is_warning():
    import vega.main  # noqa: F401  import 时设置

    assert logging.getLogger("httpx").level == logging.WARNING


def test_cors_config_wildcard_vs_whitelist(monkeypatch):
    from vega import main as main_mod
    from vega.config import get_settings

    monkeypatch.setattr(get_settings(), "cors_origins", "*")
    assert main_mod._cors_config() == (["*"], False)
    monkeypatch.setattr(get_settings(), "cors_origins", "  , ")
    assert main_mod._cors_config() == (["*"], False)
    monkeypatch.setattr(get_settings(), "cors_origins", "https://a.example.com, https://b.example.com")
    assert main_mod._cors_config() == (["https://a.example.com", "https://b.example.com"], True)


async def test_cors_wildcard_preflight_has_no_credentials(client):
    r = await client.options(
        "/api/auth/login",
        headers={"Origin": "https://other.example", "Access-Control-Request-Method": "POST"},
    )
    assert r.status_code == 200
    assert r.headers.get("access-control-allow-origin") == "*"
    assert "access-control-allow-credentials" not in r.headers


# ---------------------------------------------------------------- 3) octo 异步化（不阻塞事件循环）


async def test_octo_async_wrappers_run_off_event_loop(monkeypatch):
    main_thread = threading.current_thread()
    seen: dict = {}

    def fake_send(chat_id, body, mention_uids=None, token=None):
        seen["thread"] = threading.current_thread()
        seen["args"] = (chat_id, body, mention_uids, token)
        time.sleep(0.3)
        return True

    monkeypatch.setattr(octo, "send_text", fake_send)
    ticks = 0

    async def ticker():
        nonlocal ticks
        for _ in range(12):
            await asyncio.sleep(0.02)
            ticks += 1

    t = asyncio.create_task(ticker())
    ok = await octo.asend_text("chat-1", "hi", ["u1"], token="grp-tok")
    await t
    assert ok is True
    assert seen["thread"] is not main_thread
    assert seen["args"] == ("chat-1", "hi", ["u1"], "grp-tok")
    # urllib 阻塞 0.3s 期间事件循环仍在跑 ticker（同步调用会一次都不 tick）
    assert ticks >= 8


async def test_octo_async_wrappers_keep_sync_mocks_and_error_semantics(monkeypatch):
    monkeypatch.setattr(
        octo, "list_groups", lambda token=None: ([{"group_no": "g1", "name": "一群"}], None)
    )
    monkeypatch.setattr(octo, "group_members_ex", lambda group_no, token=None: ({"u1": "张三"}, None))
    assert await octo.alist_groups(token="t") == ([{"group_no": "g1", "name": "一群"}], None)
    assert await octo.agroup_members_ex("g1", token="t") == ({"u1": "张三"}, None)

    # 未配置时错误语义与同步版一致（不抛异常、返回原因）
    monkeypatch.undo()
    items, err = await octo.alist_groups()
    assert items == [] and "VEGA_OCTO_API_URL" in (err or "")
    members, err = await octo.agroup_members_ex("")
    assert members == {} and "群号" in (err or "")
    assert await octo.asend_text("c", "b") is False


async def test_octo_endpoints_offload_to_thread(admin_client, seeded, monkeypatch):
    main_thread = threading.current_thread()
    seen: dict = {}

    def fake_ex(group_no, token=None):
        seen["members_off_loop"] = threading.current_thread() is not main_thread
        return {"u1": "张三"}, None

    def fake_groups(token=None):
        seen["groups_off_loop"] = threading.current_thread() is not main_thread
        return [{"group_no": "g1", "name": "一群"}], None

    monkeypatch.setattr(octo, "group_members_ex", fake_ex)
    monkeypatch.setattr(octo, "list_groups", fake_groups)
    gid = seeded["group"].id
    r = await admin_client.get(f"/api/groups/{gid}/octo-members")
    assert r.status_code == 200 and r.json()["items"] == [{"uid": "u1", "nickname": "张三"}]
    r = await admin_client.get(f"/api/groups/{gid}/octo-groups")
    assert r.status_code == 200 and r.json()["items"][0]["group_no"] == "g1"
    r = await admin_client.get("/api/integrations/octo-groups")
    assert r.status_code == 200 and r.json()["items"][0]["group_no"] == "g1"
    assert seen["members_off_loop"] is True
    assert seen["groups_off_loop"] is True


async def test_notify_sends_off_event_loop(db, seeded, monkeypatch):
    loop_thread = threading.current_thread()
    seen: dict = {}

    def fake_send(chat_id, body, mention_uids=None, token=None):
        seen["off_loop"] = threading.current_thread() is not loop_thread
        return True

    monkeypatch.setattr(octo, "send_text", fake_send)
    ok = await notify(db, seeded["group"], "hi", reason="thread-test")
    assert ok is True and seen["off_loop"] is True


# ---------------------------------------------------------------- 4) groups 列表 N+1


async def test_list_groups_no_n_plus_1(admin_client, db):
    for _ in range(6):
        await _fresh_group(db, n_members=0, n_leads=1)
    with _count_sql() as c:
        r = await admin_client.get("/api/groups")
    assert r.status_code == 200 and len(r.json()) >= 7
    # 旧实现每组一次 person_ids：组数越多越多；新实现固定 groups + projects + group_tech_lead（+ 鉴权）
    assert c["n"] <= 8, f"SELECT 次数 {c['n']} 偏多，疑似 N+1 回归"


async def test_list_members_no_n_plus_1(admin_client, db):
    g, _ = await _fresh_group(db, n_members=8, n_leads=0)
    with _count_sql() as c:
        r = await admin_client.get(f"/api/groups/{g.id}/members")
    assert r.status_code == 200, r.text
    rows = r.json()
    assert len(rows) == 8
    assert all(m["gitlab_account_username"] for m in rows)
    # 旧实现每成员一次 db.get(account)：8 成员 → 12+ 条 SELECT；新实现固定几条
    assert c["n"] <= 8, f"SELECT 次数 {c['n']} 偏多，疑似 N+1 回归"


async def test_member_roundtrip_after_member_out_refactor(admin_client, db, seeded):
    """单成员路径（add_member / set_member_account）用新的 _member_out 签名后仍工作。"""
    g, _ = await _fresh_group(db, n_members=0)
    p = Person(name="新成员", gitlab_username=f"newmem-{_uid()}")
    db.add(p)
    await db.commit()
    r = await admin_client.post(f"/api/groups/{g.id}/members", json={"person_id": p.id})
    assert r.status_code == 200, r.text
    assert r.json()["person_id"] == p.id and r.json()["gitlab_account_username"] is None

    acc = PersonGitlabAccount(person_id=p.id, base_url="http://gitlab.test", username=f"newmem-{_uid()}")
    db.add(acc)
    await db.commit()
    r = await admin_client.put(
        f"/api/groups/{g.id}/members/{p.id}/account", json={"gitlab_account_id": acc.id}
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["gitlab_account_username"] == acc.username
    assert [a["username"] for a in body["gitlab_accounts"]] == [acc.username]


# ---------------------------------------------------------------- 5) code-stats collect 契约


async def test_collect_month_range_compatible_and_error_propagates(admin_client, seeded, monkeypatch):
    from vega.routers import code_stats as router_mod

    seen: list[date] = []
    fail_on: dict = {}

    async def fake_collect(db_, group_, day, system_id=None):
        seen.append(day)
        if fail_on.get("day") == day:
            return {"error": "GitLab 炸了"}
        return {"rows": 2, "files": 1, "projects": 1}

    monkeypatch.setattr(router_mod, "collect_day", fake_collect)
    gid = seeded["group"].id
    # 前端月视图一次发 30 天：必须仍然接受并返回原契约 {days, rows, files}
    r = await admin_client.post(
        f"/api/code-stats/collect?group_id={gid}&start=2026-10-01&end=2026-10-30"
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"days": 30, "rows": 60, "files": 30}
    assert len(seen) == 30 and seen[0] == date(2026, 10, 1) and seen[-1] == date(2026, 10, 30)

    # 超过 31 天仍 400
    r = await admin_client.post(
        f"/api/code-stats/collect?group_id={gid}&start=2026-10-01&end=2026-11-01"
    )
    assert r.status_code == 400

    # 某天返回 error → 400 带原因
    fail_on["day"] = date(2026, 10, 2)
    r = await admin_client.post(
        f"/api/code-stats/collect?group_id={gid}&start=2026-10-01&end=2026-10-03"
    )
    assert r.status_code == 400 and "GitLab 炸了" in r.json()["detail"]


# ---------------------------------------------------------------- 6) 队列空转退避


async def _clear_queue(db) -> None:
    await db.execute(delete(RunnerTask).where(RunnerTask.status == "queued"))
    await db.commit()


async def test_claim_next_idle_backoff(db, seeded):
    await _clear_queue(db)
    with _count_sql(lambda s: "UPDATE RUNNER_TASK SET STATUS='CLAIMED'" in s) as c:
        t0 = time.perf_counter()
        assert await claim_next(515151, wait_s=2.0) is None
        elapsed = time.perf_counter() - t0
    assert elapsed >= 1.9
    # 旧实现固定 200ms 轮询，2s 要打 10+ 次 UPDATE；退避后 0/0.2/0.6/1.4/2.0 共 5 次
    assert 2 <= c["n"] <= 6, f"2s 内空转 UPDATE {c['n']} 次"


async def test_claim_next_picks_up_new_task_while_idle(db, seeded):
    await _clear_queue(db)
    rid = 525252

    async def _late_enqueue():
        await asyncio.sleep(0.5)
        async with sessionmaker()() as s:
            await enqueue(s, type="dev_task", payload={"prompt": "late"})

    t = asyncio.create_task(_late_enqueue())
    t0 = time.perf_counter()
    got = await claim_next(rid, wait_s=5.0)
    elapsed = time.perf_counter() - t0
    await t
    assert got is not None and got["payload"]["prompt"] == "late"
    # 0.5s 入队 + 退避窗口最多 ~1s：不能被退避拖到几秒才认领
    assert elapsed < 1.8, f"入队后 {elapsed:.2f}s 才认领到"
