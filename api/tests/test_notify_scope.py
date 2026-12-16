"""口径 A：阻塞 MR 每级只发一次、每天 09:00 汇总、消息格式稳定。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from vega import jobs as jobs_mod
from vega.gitlab import GitlabClient
from vega.models import NotifyLog, SystemOwner, utcnow

TZ = ZoneInfo("Asia/Shanghai")


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _mr(seeded, iid: int, *, updated_days: float = 0, created_days: float | None = None) -> dict:
    now = utcnow()
    updated = now - timedelta(days=updated_days)
    created = now - timedelta(days=updated_days if created_days is None else created_days)
    author = {"username": seeded["person"].gitlab_username, "name": seeded["person"].name}
    return {
        "iid": iid,
        "title": f"MR {iid}",
        "updated_at": _iso(updated),
        "created_at": _iso(created),
        "assignee": None,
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


def test_blocked_text_format_is_stable():
    """查重靠这段文本里的「仓库路径 + !iid」，格式变了老记录就匹不上。"""
    project = SimpleNamespace(path="team/repo")
    updated = utcnow() - timedelta(days=4, hours=1)
    text = jobs_mod._blocked_mr_text(project, {"iid": 5, "title": "feat: x"}, updated)
    assert text == "⏳ MR 阻塞提醒：team/repo !5《feat: x》已 4 天无动态"


async def test_blocked_each_level_once(db, seeded, monkeypatch):
    db.add(SystemOwner(system_id=seeded["project"].id, person_id=seeded["person"].id))
    await db.commit()
    calls: list[dict] = []
    _patch_notify(monkeypatch, calls)
    _patch_mrs(monkeypatch, [_mr(seeded, 7, updated_days=11)])

    first = await jobs_mod.blocked_mr_scan(db, seeded["group"])
    assert first["notified"] == 3
    assert [c["reason"] for c in calls] == ["mr_blocked", "mr_blocked_escalate", "mr_blocked_final"]

    # 模拟第一轮已落库（测试里 notify 被替换，不会自己写留痕）
    for call in calls:
        db.add(NotifyLog(group_id=seeded["group"].id, reason=call["reason"], content=call["content"], ok=True))
    await db.commit()

    second = await jobs_mod.blocked_mr_scan(db, seeded["group"])
    assert second["notified"] == 0
    assert len(calls) == 3  # 第二小时不重发


async def test_blocked_iid_suffix_does_not_swallow_neighbor(db, seeded, monkeypatch):
    """!1 的查重不能命中 !11 的历史记录：LIKE 子串匹配必须带 iid 后的《。"""
    calls: list[dict] = []
    _patch_notify(monkeypatch, calls)
    _patch_mrs(monkeypatch, [_mr(seeded, 1, updated_days=4), _mr(seeded, 11, updated_days=4)])
    db.add(
        NotifyLog(
            group_id=seeded["group"].id,
            reason="mr_blocked",
            content=jobs_mod._blocked_mr_text(
                seeded["project"], {"iid": 11, "title": "MR 11"}, utcnow() - timedelta(days=4)
            ),
            ok=True,
        )
    )
    await db.commit()

    assert (await jobs_mod.blocked_mr_scan(db, seeded["group"]))["notified"] == 1
    assert [c["reason"] for c in calls] == ["mr_blocked"]
    assert "team/repo !1《MR 1》" in calls[0]["content"]


async def test_blocked_three_day_level_once(db, seeded, monkeypatch):
    calls: list[dict] = []
    _patch_notify(monkeypatch, calls)
    _patch_mrs(monkeypatch, [_mr(seeded, 8, updated_days=4)])
    db.add(
        NotifyLog(
            group_id=seeded["group"].id,
            reason="mr_blocked",
            content=jobs_mod._blocked_mr_text(
                seeded["project"], {"iid": 8, "title": "MR 8"}, utcnow() - timedelta(days=4)
            ),
            ok=True,
        )
    )
    await db.commit()

    assert (await jobs_mod.blocked_mr_scan(db, seeded["group"]))["notified"] == 0
    assert calls == []


async def test_digest_three_sections_and_mentions(db, seeded, monkeypatch):
    calls: list[dict] = []
    _patch_notify(monkeypatch, calls)
    yesterday_noon = (datetime.now(TZ) - timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0)
    fresh_created = yesterday_noon.astimezone(timezone.utc)
    _patch_mrs(
        monkeypatch,
        [
            _mr(seeded, 1, updated_days=5, created_days=6),  # 阻塞
            _mr(seeded, 2, updated_days=0, created_days=2),  # 待评审
            {  # 昨天新增
                "iid": 3,
                "title": "MR 3",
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
    assert res == {"notified": 1, "items": 3}
    assert len(calls) == 1
    call = calls[0]
    assert call["reason"] == "mr_blocked_digest"
    text = call["content"]
    assert text.startswith("📋 待你处理（3）")
    assert "⏳ 阻塞 MR（1）" in text and "team/repo !1《MR 1》· 5 天 · @张三" in text
    assert "👀 待评审 MR（1）" in text and "team/repo !2《MR 2》· 2 天前创建 · @张三" in text
    assert "🆕 昨天新增 MR（1）" in text and "team/repo !3《MR 3》· 昨天新增 · @张三" in text
    # 阻塞 MR 不会再在「待评审」里重复出现
    assert text.count("!1《MR 1》") == 1
    assert [p.id for p in call["mention"]] == [seeded["person"].id]


async def test_digest_silent_when_nothing_todo(db, seeded, monkeypatch):
    calls: list[dict] = []
    _patch_notify(monkeypatch, calls)
    _patch_mrs(monkeypatch, [])

    res = await jobs_mod.blocked_mr_digest(db, seeded["group"])
    assert res == {"notified": 0, "items": 0}
    assert calls == []
