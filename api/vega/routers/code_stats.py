"""代码统计页数据（只读 DailyStat / FileStat，由采集任务落库）与手动补采。"""

from __future__ import annotations

import asyncio
from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import current_person, require_admin
from ..db import engine, get_db, sessionmaker
from ..jobs import collect_day
from ..models import DevGroup, Person
from ..reports import aggregate, report_range

router = APIRouter(prefix="/api/code-stats", tags=["code-stats"])

# 区间上限 31 天：前端月视图「立即采集」一次就发 30 天，不能再删；回调 400 会变成报错 toast
_COLLECT_MAX_DAYS = 31
_COLLECT_CONCURRENCY = 3  # 按天并发上限（PG 下生效；SQLite 单写锁退回串行）


@router.get("")
async def code_stats(
    group_id: int | None = None,
    system_id: int | None = None,
    person_id: int | None = None,
    start: date | None = None,
    end: date | None = None,
    db: AsyncSession = Depends(get_db),
    _me: Person = Depends(current_person),
) -> dict:
    """默认近 7 天（截止昨天）；带 start/end 按区间查，带 person_id 切人员视角。"""
    if not end:
        _, end = report_range("daily")
    if not start:
        start = end - timedelta(days=6)
    data = await aggregate(
        db, group_id=group_id, system_id=system_id, person_id=person_id, start=start, end=end
    )
    return {"start": str(start), "end": str(end), **data}


@router.post("/collect")
async def collect(
    group_id: int,
    start: date,
    end: date,
    system_id: int | None = None,
    db: AsyncSession = Depends(get_db),
    _admin: Person = Depends(require_admin),
) -> dict:
    """把区间内每天的数据重新采集入库，不推送报表（看当天数据、补历史都走这里）。

    串行跑满 31 天会把一次请求拖到分钟级：PG 下按天并发（每天独立 session，同一 session
    不能并发），SQLite（单写锁）退回串行。响应契约 {days, rows, files} 不变。
    """
    group = await db.get(DevGroup, group_id)
    if not group:
        raise HTTPException(404, "研发组不存在")
    span = (end - start).days + 1
    if end < start or span > _COLLECT_MAX_DAYS:
        raise HTTPException(400, "区间需在 31 天以内")
    day_list = [start + timedelta(days=i) for i in range(span)]
    if engine().dialect.name != "postgresql":
        results = [await collect_day(db, group, day, system_id) for day in day_list]
    else:
        sem = asyncio.Semaphore(_COLLECT_CONCURRENCY)
        sm = sessionmaker()

        async def _one(day: date) -> dict:
            async with sem, sm() as s:
                return await collect_day(s, group, day, system_id)

        results = list(await asyncio.gather(*(_one(day) for day in day_list)))
    rows = files = days = 0
    for res in results:
        if "error" in res:
            raise HTTPException(400, res["error"])
        rows += res["rows"]
        files += res["files"]
        days += 1
    return {"days": days, "rows": rows, "files": files}
