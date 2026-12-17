"""API 性能回归：列表 N+1 批量化、plan messages 分页参数、docs 只取长度、tasks 列表不取 snapshot。"""

from __future__ import annotations

import contextlib
import uuid

from sqlalchemy import event

from vega.db import engine
from vega.models import (
    DevGroup,
    DevTask,
    Person,
    PlanMessage,
    Project,
    ProjectLeader,
    Requirement,
    RequirementDoc,
    System,
    SystemOwner,
    SystemPM,
    SystemQaOwner,
)

# ---------------------------------------------------------------- helpers


def _uid() -> str:
    return uuid.uuid4().hex[:8]


@contextlib.contextmanager
def _capture_sql():
    stmts: list[str] = []

    def _before(conn, cursor, statement, parameters, context, executemany):
        stmts.append(statement)

    event.listen(engine().sync_engine, "before_cursor_execute", _before)
    try:
        yield stmts
    finally:
        event.remove(engine().sync_engine, "before_cursor_execute", _before)


def _from_table(stmts: list[str], table: str) -> list[str]:
    marker = f"FROM {table}"
    return [s for s in stmts if marker in s]


async def _mk_req(db, seeded, tag: str, **kw) -> Requirement:
    r = Requirement(
        system_id=seeded["project"].id,
        code=f"PERF-{tag}-{_uid()}",
        title=f"perf {tag}",
        status="pool",
        **kw,
    )
    db.add(r)
    await db.commit()
    await db.refresh(r)
    return r


# ---------------------------------------------------------------- 1) N+1 批量化


async def test_systems_list_batches_person_links(admin_client, db, seeded):
    gid = seeded["group"].id
    person_id = seeded["person"].id
    created: list[int] = []
    for i in range(8):
        s = System(
            group_id=gid,
            gitlab_project_id=900000 + i * 1000 + gid,
            path=f"team/perf-{i}",
            name=f"perf-sys-{i}-{gid}",
            code_prefix=f"P{i}",
        )
        db.add(s)
        await db.flush()
        db.add(SystemPM(system_id=s.id, person_id=person_id))
        db.add(SystemOwner(system_id=s.id, person_id=person_id))
        db.add(SystemQaOwner(system_id=s.id, person_id=person_id))
        created.append(s.id)
    await db.commit()

    with _capture_sql() as stmts:
        r = await admin_client.get(f"/api/systems?group_id={gid}")
    assert r.status_code == 200, r.text
    items = {x["id"]: x for x in r.json()}
    for sid in created:
        assert items[sid]["tech_lead_person_ids"] == [person_id]
        assert items[sid]["owner_person_ids"] == [person_id]
        assert items[sid]["qa_owner_person_ids"] == [person_id]

    # 每个关联表只查 1 次（旧实现是每系统 ×3 次）
    assert len(_from_table(stmts, "system_pm")) == 1, "system_pm 应为单次批量查询"
    assert len(_from_table(stmts, "system_owner")) == 1, "system_owner 应为单次批量查询"
    assert len(_from_table(stmts, "system_qa_owner")) == 1, "system_qa_owner 应为单次批量查询"
    selects = [s for s in stmts if s.lstrip().upper().startswith("SELECT")]
    assert len(selects) <= 10, f"SELECT 次数 {len(selects)} 偏多，疑似 N+1 回归"


async def test_projects_list_batches_leaders_and_groups(admin_client, db, seeded):
    person_id = seeded["person"].id
    created: dict[int, int] = {}
    for i in range(6):
        p = Project(name=f"perf-proj-{i}-{_uid()}", code=f"PP{i}", octo_group_no=None)
        db.add(p)
        await db.flush()
        db.add(ProjectLeader(project_id=p.id, person_id=person_id))
        g = DevGroup(name=f"perf-pg-{p.id}", webhook_secret=f"whs-projperf-{p.id}")
        g.project_id = p.id
        db.add(g)
        await db.flush()
        created[p.id] = g.id
    await db.commit()

    with _capture_sql() as stmts:
        r = await admin_client.get("/api/projects")
    assert r.status_code == 200, r.text
    items = {x["id"]: x for x in r.json()}
    for pid, gid in created.items():
        assert items[pid]["name"].startswith("perf-proj-")
        assert items[pid]["leader_person_ids"] == [person_id]
        assert items[pid]["group_ids"] == [gid]

    # 旧实现每项目 2 次查询（leader + groups）
    assert len(_from_table(stmts, "project_leader")) == 1
    assert len(_from_table(stmts, "dev_group")) == 1
    selects = [s for s in stmts if s.lstrip().upper().startswith("SELECT")]
    assert len(selects) <= 10, f"SELECT 次数 {len(selects)} 偏多，疑似 N+1 回归"


async def test_requirements_list_batches_claimant_and_proposer(admin_client, db, seeded):
    person = seeded["person"]
    other = Person(name="提出人", username=f"perf-prop-{_uid()}", gitlab_username=f"perf-prop-{_uid()}")
    db.add(other)
    await db.commit()
    reqs = []
    for i in range(5):
        reqs.append(
            await _mk_req(db, seeded, f"list{i}", claimant_id=person.id, proposer_id=other.id)
        )

    with _capture_sql() as stmts:
        r = await admin_client.get(f"/api/requirements?system_id={seeded['project'].id}")
    assert r.status_code == 200, r.text
    items = {x["id"]: x for x in r.json()}
    for req in reqs:
        assert items[req.id]["claimant_name"] == person.name
        assert items[req.id]["proposer_name"] == "提出人"

    # 旧实现每行 2 次 db.get(Person)（主键点查）；现在只应有一次 IN 批量查人
    # 旧实现每行 2 次 db.get(Person)（主键点查）；现在只允许鉴权那 1 次
    point_lookups = [s for s in stmts if "FROM person" in s and "person.id = ?" in s]
    assert len(point_lookups) <= 1, f"仍有逐行查人: {point_lookups[:2]}"
    person_sql = _from_table(stmts, "person")
    assert len(person_sql) <= 4, f"person 查询次数 {len(person_sql)} 偏多"
    assert any("PERSON.ID IN" in s.upper() for s in person_sql), "应有一次 IN 批量查人"


# ---------------------------------------------------------------- 2) plan messages 分页参数


async def _mk_messages(db, req_id: int) -> list[PlanMessage]:
    rows: list[PlanMessage] = []
    for i in range(4):
        m = PlanMessage(
            requirement_id=req_id, role="user" if i % 2 == 0 else "assistant", content=f"plan-{i}", mode="plan"
        )
        db.add(m)
        rows.append(m)
    for i in range(2):
        m = PlanMessage(requirement_id=req_id, role="user", content=f"req-{i}", mode="requirement")
        db.add(m)
        rows.append(m)
    await db.commit()
    for m in rows:
        await db.refresh(m)
    return rows


async def test_plan_messages_limit_and_before_id(admin_client, db, seeded):
    req = await _mk_req(db, seeded, "msg")
    rows = await _mk_messages(db, req.id)
    plan_ids = sorted(m.id for m in rows if m.mode == "plan")
    all_ids = sorted(m.id for m in rows)

    # 默认（不传参数）：全量、升序，行为不变
    r = await admin_client.get(f"/api/requirements/{req.id}/plan/messages")
    assert r.status_code == 200
    body = r.json()
    assert isinstance(body, list)
    assert [m["id"] for m in body] == all_ids
    full_keys = set(body[0].keys())

    # limit 取最近 N 条，仍按 id 升序返回
    r = await admin_client.get(f"/api/requirements/{req.id}/plan/messages?mode=plan&limit=2")
    assert r.status_code == 200
    got = r.json()
    assert [m["id"] for m in got] == plan_ids[-2:]
    assert set(got[0].keys()) == full_keys
    assert [m["content"] for m in got] == ["plan-2", "plan-3"]

    # before_id 向前翻页（可带 limit）
    r = await admin_client.get(
        f"/api/requirements/{req.id}/plan/messages?mode=plan&limit=2&before_id={plan_ids[-2]}"
    )
    assert r.status_code == 200
    assert [m["id"] for m in r.json()] == plan_ids[:2]

    # 只传 before_id 不传 limit：返回更早的全部
    r = await admin_client.get(
        f"/api/requirements/{req.id}/plan/messages?mode=plan&before_id={plan_ids[2]}"
    )
    assert r.status_code == 200
    assert [m["id"] for m in r.json()] == plan_ids[:2]

    # 非法 limit 仍走 422
    r = await admin_client.get(f"/api/requirements/{req.id}/plan/messages?limit=0")
    assert r.status_code == 422


async def test_plan_stream_sets_no_cache_header(admin_client, db, seeded):
    from vega.routers.requirements import plan_stream

    req = await _mk_req(db, seeded, "sse")
    resp = await plan_stream(req.id, mode=None, authorization=admin_client.headers["authorization"])
    assert resp.media_type == "text/event-stream"
    assert resp.headers["cache-control"] == "no-cache"
    await resp.body_iterator.aclose()


# ---------------------------------------------------------------- 3) list_docs 只取长度


async def test_list_docs_uses_sql_length(admin_client, db, seeded):
    req = await _mk_req(db, seeded, "docs")
    content_cn = ("中文文档内容" * 100).encode("utf-8")  # 1800 字节（字符数 600）
    db.add(RequirementDoc(requirement_id=req.id, filename="a.docx", version=1, is_final=False, content=content_cn))
    db.add(RequirementDoc(requirement_id=req.id, filename="b.md", version=2, is_final=True, content=b"abc"))
    await db.commit()

    with _capture_sql() as stmts:
        r = await admin_client.get(f"/api/requirements/{req.id}/docs")
    assert r.status_code == 200, r.text
    docs = r.json()
    assert [(d["filename"], d["size"], d["version"], d["is_final"]) for d in docs] == [
        ("a.docx", len(content_cn), 1, False),
        ("b.md", 3, 2, True),
    ]
    doc_sql = _from_table(stmts, "requirement_doc")
    assert doc_sql, "未捕获到 requirement_doc 查询"
    assert any("length(" in s.lower() for s in doc_sql), "应在 SQL 里算长度而非取全文"
    assert all("requirement_doc.content," not in s for s in doc_sql), "不应 SELECT 全文列"


# ---------------------------------------------------------------- 4) tasks 列表不取 snapshot


async def test_tasks_list_does_not_load_snapshot(admin_client, db, seeded):
    req = await _mk_req(db, seeded, "task")
    person = seeded["person"]
    big = "x" * 50000
    for i in range(3):
        db.add(
            DevTask(
                requirement_id=req.id,
                system_id=seeded["project"].id,
                code=f"TASK-PERF-{_uid()}-{i}",
                status="pending",
                creator_id=person.id,
                title=f"t{i}",
                scope="s",
                snapshot={"prompt": big, "model": "m"},
            )
        )
    await db.commit()

    with _capture_sql() as stmts:
        r = await admin_client.get(f"/api/dev-tasks?requirement_id={req.id}")
    assert r.status_code == 200, r.text
    rows = r.json()
    assert len(rows) == 3
    assert all(x["title"] and x["status"] == "pending" and x["dispatch_error"] is None for x in rows)
    task_sql = [s for s in _from_table(stmts, "dev_task") if s.lstrip().upper().startswith("SELECT")]
    assert len(task_sql) == 1, f"dev_task 列表应只查 1 次，实际 {len(task_sql)}"
    assert "snapshot" not in task_sql[0], "列表查询不应取 snapshot 大字段"
    # 仍应带上 DevTaskOut 需要的列
    for col in ("dispatch_error", "created_at", "mr_url", "scope"):
        assert col in task_sql[0]
