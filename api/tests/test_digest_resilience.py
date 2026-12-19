"""阻塞汇总容错：GitLab 读重试、单项目失败隔离、调度层有限重试与幂等。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
import pytest

from vega import gitlab as gl_mod
from vega import jobs as jobs_mod
from vega import scheduler as sched_mod
from vega.gitlab import GitlabClient
from vega.models import DevGroup, System, utcnow

TZ = ZoneInfo("Asia/Shanghai")


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _mr(seeded, iid: int, *, updated_days: float = 4) -> dict:
    now = utcnow()
    ts = _iso(now - timedelta(days=updated_days))
    return {
        "iid": iid,
        "title": f"MR {iid}",
        "updated_at": ts,
        "created_at": ts,
        "assignee": None,
        "author": {"username": seeded["person"].gitlab_username, "name": seeded["person"].name},
    }


async def test_gitlab_get_retries_transient_errors(monkeypatch):
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr(gl_mod.asyncio, "sleep", fake_sleep)
    attempts = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise httpx.ConnectTimeout("timeout", request=req)
        return httpx.Response(200, json={"id": 7})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        got = await GitlabClient("https://gl.test", "t").get_project(c, 7)
    assert got == {"id": 7}
    assert attempts == 3
    assert sleeps == [1.0, 2.0]


async def test_gitlab_write_does_not_retry(monkeypatch):
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr(gl_mod.asyncio, "sleep", fake_sleep)
    attempts = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ConnectTimeout("timeout", request=req)

    gl = GitlabClient("https://gl.test", "t")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        with pytest.raises(httpx.ConnectTimeout):
            await gl.add_mr_note(c, 1, 2, "hi")
        with pytest.raises(httpx.ConnectTimeout):
            await gl.merge_mr(c, 1, 2, "abc")
    assert attempts == 2
    assert sleeps == []


async def test_digest_partial_failure_still_notifies(db, seeded, monkeypatch):
    """单个项目拉取失败不拖垮整组汇总，正文注明失败项目。"""
    other = System(
        group_id=seeded["group"].id,
        gitlab_project_id=9000 + seeded["group"].id,
        path="team/other",
        name="other",
        code_prefix="OTH",
        default_branch="master",
    )
    db.add(other)
    await db.commit()
    failed_id = seeded["project"].gitlab_project_id

    async def fake_mrs(self, client, project_id, **params):
        if project_id == failed_id:
            raise httpx.ConnectTimeout("timeout")
        return [_mr(seeded, 1)]

    monkeypatch.setattr(GitlabClient, "list_merge_requests", fake_mrs)
    calls: list[dict] = []

    async def fake_notify(db_, group, content, *, reason, mention=None):
        calls.append({"content": content, "reason": reason})
        return True

    monkeypatch.setattr(jobs_mod, "notify", fake_notify)
    res = await jobs_mod.blocked_mr_digest(db, seeded["group"])
    assert res == {"notified": 1, "items": 1}
    assert len(calls) == 1
    text = calls[0]["content"]
    assert "team/other !1《MR 1》" in text
    assert "team/repo" in text and "暂时拉取失败" in text


async def test_digest_partial_failure_without_items_returns_error(db, seeded, monkeypatch):
    """部分项目失败且其余项目无待办：不能静默当成功，返回 error 让调度层重试。"""
    other = System(
        group_id=seeded["group"].id,
        gitlab_project_id=9100 + seeded["group"].id,
        path="team/empty",
        name="empty",
        code_prefix="EMP",
        default_branch="master",
    )
    db.add(other)
    await db.commit()
    failed_id = seeded["project"].gitlab_project_id

    async def fake_mrs(self, client, project_id, **params):
        if project_id == failed_id:
            raise httpx.ConnectTimeout("timeout")
        return []

    monkeypatch.setattr(GitlabClient, "list_merge_requests", fake_mrs)
    calls: list[dict] = []

    async def fake_notify(db_, group, content, *, reason, mention=None):
        calls.append({"content": content})
        return True

    monkeypatch.setattr(jobs_mod, "notify", fake_notify)
    res = await jobs_mod.blocked_mr_digest(db, seeded["group"])
    assert "error" in res
    assert "team/repo" in res["error"]
    assert calls == []


async def test_digest_all_projects_failed_returns_error(db, seeded, monkeypatch):
    async def fake_mrs(self, client, project_id, **params):
        raise httpx.ConnectTimeout("timeout")

    monkeypatch.setattr(GitlabClient, "list_merge_requests", fake_mrs)
    calls: list[dict] = []

    async def fake_notify(db_, group, content, *, reason, mention=None):
        calls.append({"content": content})
        return True

    monkeypatch.setattr(jobs_mod, "notify", fake_notify)
    res = await jobs_mod.blocked_mr_digest(db, seeded["group"])
    assert "error" in res
    assert calls == []


async def test_digest_job_retries_failed_group_without_duplicates(db, seeded, monkeypatch):
    """成功组不重复发；失败组排 15 分钟后重试，成功后不再排。"""
    other = DevGroup(name=f"g2-{seeded['group'].id}", octo_group_no="77777")
    db.add(other)
    await db.commit()
    groups = [seeded["group"], other]

    now = datetime(2026, 12, 19, 9, 0, tzinfo=TZ)
    sched_mod._digest_done.clear()
    monkeypatch.setattr(sched_mod, "_digest_now", lambda: now)

    async def fake_groups():
        return groups

    monkeypatch.setattr(sched_mod, "_groups", fake_groups)
    calls: list[int] = []
    failed_once = {other.id}

    async def fake_digest(db_, group):
        calls.append(group.id)
        if group.id in failed_once:
            failed_once.discard(group.id)
            return {"error": "GitLab 拉取全部失败"}
        return {"notified": 1, "items": 1}

    monkeypatch.setattr(sched_mod, "blocked_mr_digest", fake_digest)
    added: list[tuple[str, str, dict]] = []

    class FakeScheduler:
        def add_job(self, func, trigger, **kwargs):
            added.append((func.__name__, trigger, kwargs))

    monkeypatch.setattr(sched_mod, "scheduler", FakeScheduler())
    await sched_mod._job_blocked_digest()
    assert calls == [seeded["group"].id, other.id]
    assert added == [
        (
            "_job_blocked_digest",
            "date",
            {
                "run_date": now + timedelta(minutes=15),
                "id": "blocked_mr_digest_retry",
                "replace_existing": True,
                "max_instances": 1,
            },
        )
    ]

    # 重试只跑失败组；成功即止，且再调也不会重复通知已成功组
    await sched_mod._job_blocked_digest()
    assert calls == [seeded["group"].id, other.id, other.id]
    assert len(added) == 1
    await sched_mod._job_blocked_digest()
    assert calls == [seeded["group"].id, other.id, other.id]


async def test_digest_job_retry_stops_after_11(seeded, monkeypatch):
    now = datetime(2026, 12, 19, 10, 50, tzinfo=TZ)
    sched_mod._digest_done.clear()
    monkeypatch.setattr(sched_mod, "_digest_now", lambda: now)

    async def fake_groups():
        return [seeded["group"]]

    async def fake_digest(db_, group):
        raise httpx.ConnectTimeout("timeout")

    monkeypatch.setattr(sched_mod, "_groups", fake_groups)
    monkeypatch.setattr(sched_mod, "blocked_mr_digest", fake_digest)
    added: list[dict] = []

    class FakeScheduler:
        def add_job(self, func, trigger, **kwargs):
            added.append(kwargs)

    monkeypatch.setattr(sched_mod, "scheduler", FakeScheduler())
    await sched_mod._job_blocked_digest()
    assert added == []  # 10:50 + 15min > 11:00，不再排重试
