"""阻塞 MR 口径：每天 09:00 一条五节汇总，同一条只进最严重的一节，不再逐条逐级推送。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from vega import jobs as jobs_mod
from vega.gitlab import GitlabClient
from vega.models import GroupTechLead, Person, Project, utcnow

TZ = ZoneInfo("Asia/Shanghai")


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _mr(
    seeded,
    iid: int,
    *,
    updated_days: float = 0,
    created_days: float | None = None,
    assignee: dict | None = None,
) -> dict:
    now = utcnow()
    updated = now - timedelta(days=updated_days)
    created = now - timedelta(days=updated_days if created_days is None else created_days)
    author = {"username": seeded["person"].gitlab_username, "name": seeded["person"].name}
    return {
        "iid": iid,
        "title": f"MR {iid}",
        "updated_at": _iso(updated),
        "created_at": _iso(created),
        "assignee": assignee,
        "author": author,
    }


def _patch_mrs(monkeypatch, mrs: list[dict]) -> None:
    async def fake(self, client, project_id, **params):
        return list(mrs)

    monkeypatch.setattr(GitlabClient, "list_merge_requests", fake)


def _patch_notify(monkeypatch, calls: list[dict]) -> None:
    async def fake(db, group, content, *, reason, mention=None):
        calls.append({"content": content, "reason": reason, "mention": list(mention or [])})
        return True

    monkeypatch.setattr(jobs_mod, "notify", fake)


def _patch_notify_project(monkeypatch, calls: list[dict]) -> None:
    async def fake(db, project, content, *, reason, mention=None, source_group):
        calls.append(
            {
                "project": project,
                "content": content,
                "reason": reason,
                "mention": list(mention or []),
                "source_group": source_group,
            }
        )
        return True

    monkeypatch.setattr(jobs_mod, "notify_project", fake)


async def test_digest_five_sections_most_severe_once(db, seeded, monkeypatch):
    """五节按严重度排列，每条 MR 只出现一次。"""
    calls: list[dict] = []
    _patch_notify(monkeypatch, calls)
    yesterday_noon = (datetime.now(TZ) - timedelta(days=1)).replace(
        hour=12, minute=0, second=0, microsecond=0
    )
    fresh_created = yesterday_noon.astimezone(timezone.utc)
    _patch_mrs(
        monkeypatch,
        [
            _mr(seeded, 1, updated_days=11, created_days=12),  # 超 10 天
            _mr(seeded, 2, updated_days=8, created_days=9),  # 超 7 天
            _mr(seeded, 3, updated_days=4, created_days=5),  # 超 3 天（也已满 7 天内创建，只进这节）
            _mr(seeded, 4, updated_days=0, created_days=3),  # 待评审
            {  # 昨天新增（同时也在近 7 天内，只进这节）
                "iid": 5,
                "title": "MR 5",
                "updated_at": _iso(fresh_created),
                "created_at": _iso(fresh_created),
                "assignee": None,
                "author": {
                    "username": seeded["person"].gitlab_username,
                    "name": seeded["person"].name,
                },
            },
        ],
    )
    res = await jobs_mod.blocked_mr_digest(db, seeded["group"])
    assert res == {"notified": 1, "items": 5}
    assert len(calls) == 1
    call = calls[0]
    assert call["reason"] == "mr_blocked_digest"
    text = call["content"]
    assert text.startswith("📋 待你处理（5）")
    headers = [
        "🚨 超 10 天 · 技术负责人兜底（1）",
        "⚠️ 超 7 天 · 系统负责人（1）",
        "⏳ 超 3 天 · 待处理（1）",
        "👀 待评审 MR（1）",
        "🆕 昨天新增 MR（1）",
    ]
    positions = [text.index(header) for header in headers]
    assert positions == sorted(positions)  # 严重度从高到低
    assert "team/repo !1《MR 1》· 11 天 · @张三" in text
    assert "team/repo !2《MR 2》· 8 天 · @张三" in text
    assert "team/repo !3《MR 3》· 4 天 · @张三" in text
    assert "team/repo !4《MR 4》· 3 天 · @张三" in text
    assert "team/repo !5《MR 5》· 1 天 · @张三" in text
    for iid in range(1, 6):
        assert text.count(f"!{iid}《") == 1  # 不跨节重复
    assert [p.id for p in call["mention"]] == [seeded["person"].id]


async def test_digest_mentions_deduped(db, seeded, monkeypatch):
    """同一个人被多条 MR 提到，只 @ 一次。"""
    calls: list[dict] = []
    _patch_notify(monkeypatch, calls)
    _patch_mrs(monkeypatch, [_mr(seeded, 1, updated_days=4), _mr(seeded, 2, updated_days=4)])
    await jobs_mod.blocked_mr_digest(db, seeded["group"])
    assert [p.id for p in calls[0]["mention"]] == [seeded["person"].id]


async def test_digest_mention_cap_20(db, seeded, monkeypatch):
    """@ 集合最多 20 人。"""
    people: list[Person] = []
    for i in range(22):
        handle = f"owner{i}-{seeded['group'].id}"
        p = Person(name=f"处理人{i}", username=handle, gitlab_username=handle, roles=["dev"])
        db.add(p)
        people.append(p)
    await db.commit()
    mrs = [
        _mr(seeded, i, updated_days=4, assignee={"username": p.gitlab_username, "name": p.name})
        for i, p in enumerate(people, start=1)
    ]
    calls: list[dict] = []
    _patch_notify(monkeypatch, calls)
    _patch_mrs(monkeypatch, mrs)
    await jobs_mod.blocked_mr_digest(db, seeded["group"])
    ids = [p.id for p in calls[0]["mention"]]
    assert len(ids) == 20
    assert len(set(ids)) == 20


async def test_digest_final_tier_sends_one_project_group_message(db, seeded, monkeypatch):
    """超 10 天的 MR 汇总成一条发项目群，@ 研发组负责人。"""
    project = Project(name=f"p-{seeded['group'].id}", octo_group_no="77777")
    db.add(project)
    await db.flush()
    seeded["group"].project_id = project.id
    handle = f"lisi-{seeded['group'].id}"
    lead = Person(name="李四", username=handle, gitlab_username=handle, roles=["dev"])
    db.add(lead)
    await db.flush()
    db.add(GroupTechLead(group_id=seeded["group"].id, person_id=lead.id))
    await db.commit()
    calls: list[dict] = []
    project_calls: list[dict] = []
    _patch_notify(monkeypatch, calls)
    _patch_notify_project(monkeypatch, project_calls)
    _patch_mrs(monkeypatch, [_mr(seeded, 1, updated_days=11), _mr(seeded, 2, updated_days=12)])
    res = await jobs_mod.blocked_mr_digest(db, seeded["group"])
    assert res == {"notified": 1, "items": 2}
    assert len(calls) == 1 and len(project_calls) == 1  # 项目群只发一条
    call = project_calls[0]
    assert call["reason"] == "mr_blocked_digest"
    assert call["source_group"].id == seeded["group"].id
    assert call["content"].startswith("📣 项目级提醒：研发组「")
    assert "team/repo !1《MR 1》" in call["content"]
    assert "team/repo !2《MR 2》" in call["content"]
    assert [p.id for p in call["mention"]] == [lead.id]


async def test_digest_no_project_message_below_final(db, seeded, monkeypatch):
    """没到 10 天不进项目群。"""
    project = Project(name=f"p2-{seeded['group'].id}", octo_group_no="77777")
    db.add(project)
    await db.flush()
    seeded["group"].project_id = project.id
    await db.commit()
    calls: list[dict] = []
    project_calls: list[dict] = []
    _patch_notify(monkeypatch, calls)
    _patch_notify_project(monkeypatch, project_calls)
    _patch_mrs(monkeypatch, [_mr(seeded, 1, updated_days=8)])
    await jobs_mod.blocked_mr_digest(db, seeded["group"])
    assert len(calls) == 1
    assert project_calls == []


async def test_digest_silent_when_nothing_todo(db, seeded, monkeypatch):
    calls: list[dict] = []
    _patch_notify(monkeypatch, calls)
    _patch_mrs(monkeypatch, [])
    res = await jobs_mod.blocked_mr_digest(db, seeded["group"])
    assert res == {"notified": 0, "items": 0}
    assert calls == []


def test_blocked_scan_removed():
    """09:00 之前不再有任何阻塞单发：逐条/逐级扫描与查重入口已删除。"""
    assert not hasattr(jobs_mod, "blocked_mr_scan")
    assert not hasattr(jobs_mod, "_blocked_notified")
    assert not hasattr(jobs_mod, "_blocked_mr_text")


def test_scheduler_only_schedules_daily_digest(monkeypatch):
    """定时器里阻塞 MR 只剩每天 09:00 的汇总，没有每小时扫描。"""
    from vega import scheduler as sched_mod

    added: list[tuple[str, str, dict]] = []

    class FakeScheduler:
        def add_job(self, func, trigger, **kwargs):
            added.append((func.__name__, trigger, kwargs))

        def start(self):
            pass

    monkeypatch.setattr(sched_mod, "scheduler", FakeScheduler())
    sched_mod.start_scheduler()
    blocked = [job for job in added if "blocked" in job[0] or "blocked" in job[2].get("id", "")]
    assert blocked == [
        (
            "_job_blocked_digest",
            "cron",
            {"hour": 9, "minute": 0, "id": "blocked_mr_digest", "max_instances": 1},
        )
    ]
