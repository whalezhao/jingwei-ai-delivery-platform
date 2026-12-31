"""人工微调（Fine-tune）HTTP API：线程/多轮对话/SSE/完成/取消/预览/接口调试/附件。"""

from __future__ import annotations

import asyncio
import json
import logging
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import current_person
from ..bus import bus
from ..config import get_settings
from ..db import get_db, sessionmaker
from .. import fine_tune as ft
from ..fine_tune import FineTuneError
from ..models import (
    FineTuneAttachment,
    FineTuneBranch,
    FineTuneEvent,
    FineTuneJob,
    FineTunePreview,
    FineTuneThread,
    FineTuneTurn,
    Person,
    Requirement,
    System,
    utcnow,
)
from ..schemas import FineTuneApiCallIn, FineTuneMessageIn, FineTunePreviewIn, FineTuneThreadIn

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/requirements/{req_id}/fine-tune", tags=["fine-tune"])

MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024
MAX_ATTACHMENTS = 10


async def _get_req(db: AsyncSession, req_id: int) -> Requirement:
    req = await db.get(Requirement, req_id)
    if not req:
        raise HTTPException(404, "需求不存在")
    return req


def _can_write(req: Requirement, me: Person) -> bool:
    return req.claimant_id == me.id or me.is_admin


def _require_write(req: Requirement, me: Person) -> None:
    if not _can_write(req, me):
        raise HTTPException(403, "只有需求认领人或管理员可以操作微调")


async def _get_thread(db: AsyncSession, req_id: int, thread_id: int) -> FineTuneThread:
    thread = await db.get(FineTuneThread, thread_id)
    if not thread or thread.requirement_id != req_id:
        raise HTTPException(404, "微调线程不存在")
    return thread


def _ft_error(exc: FineTuneError) -> HTTPException:
    return HTTPException(exc.status_code, str(exc))


@router.get("")
async def get_fine_tune_overview(
    req_id: int,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    req = await _get_req(db, req_id)
    avail = await ft.requirement_availability(db, req)
    threads = (
        await db.scalars(
            select(FineTuneThread)
            .where(FineTuneThread.requirement_id == req.id)
            .order_by(FineTuneThread.id.desc())
        )
    ).all()
    running_threads = set(
        (
            await db.scalars(
                select(FineTuneTurn.thread_id)
                .join(FineTuneThread, FineTuneThread.id == FineTuneTurn.thread_id)
                .where(
                    FineTuneThread.requirement_id == req.id,
                    FineTuneTurn.role == "user",
                    FineTuneTurn.status == "running",
                )
            )
        ).all()
    )
    branches_by_thread: dict[int, list[dict]] = {}
    if threads:
        rows = (
            await db.scalars(
                select(FineTuneBranch)
                .where(FineTuneBranch.thread_id.in_([t.id for t in threads]))
                .order_by(FineTuneBranch.id)
            )
        ).all()
        sys_names = {
            s.id: s.name
            for s in (
                await db.scalars(
                    select(System).where(System.id.in_([b.system_id for b in rows] or [0]))
                )
            ).all()
        }
        for b in rows:
            branches_by_thread.setdefault(b.thread_id, []).append(
                {**ft.branch_to_out(b), "system_name": sys_names.get(b.system_id)}
            )
    return {
        **avail,
        "can_write": _can_write(req, me),
        "threads": [
            {
                **ft.thread_to_out(t),
                "running": t.id in running_threads,
                "branches": branches_by_thread.get(t.id, []),
            }
            for t in threads
        ],
    }


@router.post("/threads")
async def create_fine_tune_thread(
    req_id: int,
    body: FineTuneThreadIn,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    req = await _get_req(db, req_id)
    _require_write(req, me)
    try:
        thread = await ft.create_thread(
            db, req, me, title=body.title, system_ids=body.system_ids
        )
    except FineTuneError as e:
        raise _ft_error(e) from e
    return await ft.thread_detail(db, thread)


@router.get("/threads/{thread_id}")
async def get_fine_tune_thread(
    req_id: int,
    thread_id: int,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    await _get_req(db, req_id)
    thread = await _get_thread(db, req_id, thread_id)
    detail = await ft.thread_detail(db, thread)
    detail["can_write"] = _can_write(await _get_req(db, req_id), me)
    return detail


@router.post("/threads/{thread_id}/messages")
async def post_fine_tune_message(
    req_id: int,
    thread_id: int,
    body: FineTuneMessageIn,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    req = await _get_req(db, req_id)
    _require_write(req, me)
    thread = await _get_thread(db, req_id, thread_id)
    try:
        return await ft.send_message(
            db,
            req,
            thread,
            me,
            content=body.content,
            annotations=[a.model_dump(exclude_none=True) for a in body.annotations],
            attachment_ids=body.attachment_ids,
            system_ids=body.system_ids,
        )
    except FineTuneError as e:
        raise _ft_error(e) from e


@router.post("/threads/{thread_id}/finish")
async def finish_fine_tune_thread(
    req_id: int,
    thread_id: int,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    req = await _get_req(db, req_id)
    _require_write(req, me)
    thread = await _get_thread(db, req_id, thread_id)
    return await ft.finish_thread(db, req, thread, me)


@router.post("/threads/{thread_id}/cancel")
async def cancel_fine_tune_turn(
    req_id: int,
    thread_id: int,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    req = await _get_req(db, req_id)
    _require_write(req, me)
    thread = await _get_thread(db, req_id, thread_id)
    return await ft.cancel_active_turn(db, thread, req)


@router.post("/threads/{thread_id}/attachments")
async def upload_fine_tune_attachment(
    req_id: int,
    thread_id: int,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    req = await _get_req(db, req_id)
    _require_write(req, me)
    thread = await _get_thread(db, req_id, thread_id)
    name = (file.filename or "attachment").replace("\\", "/").rsplit("/", 1)[-1] or "attachment"
    raw = await file.read()
    if not raw:
        raise HTTPException(400, "空文件")
    if len(raw) > MAX_ATTACHMENT_BYTES:
        raise HTTPException(400, f"单个附件不能超过 {MAX_ATTACHMENT_BYTES // 1024 // 1024}MB")
    pending = (
        await db.scalar(
            select(func.count())
            .select_from(FineTuneAttachment)
            .where(
                FineTuneAttachment.thread_id == thread.id,
                FineTuneAttachment.uploaded_by == me.id,
                FineTuneAttachment.turn_id.is_(None),
            )
        )
        or 0
    )
    if pending >= MAX_ATTACHMENTS:
        raise HTTPException(400, f"一次最多 {MAX_ATTACHMENTS} 个附件")
    att = FineTuneAttachment(
        requirement_id=req.id,
        thread_id=thread.id,
        uploaded_by=me.id,
        filename=name,
        mime=file.content_type or "application/octet-stream",
        size=len(raw),
        content=raw,
    )
    db.add(att)
    await db.commit()
    await db.refresh(att)
    return ft.attachment_to_out(att)


@router.get("/attachments/{att_id}")
async def download_fine_tune_attachment(
    req_id: int,
    att_id: int,
    authorization: str = Header(default=""),
    db: AsyncSession = Depends(get_db),
) -> Response:
    me = await current_person(authorization=authorization, db=db)
    await _get_req(db, req_id)
    att = await db.get(FineTuneAttachment, att_id)
    if not att or att.requirement_id != req_id:
        raise HTTPException(404, "附件不存在")
    fn = quote(att.filename)
    return Response(
        att.content,
        media_type=att.mime or "application/octet-stream",
        headers={"content-disposition": f"inline; filename*=UTF-8''{fn}"},
    )


# ---------------------------------------------------------------------------
# 预览与接口调试
# ---------------------------------------------------------------------------


def _public_host(request: Request) -> str:
    s = get_settings()
    if s.preview_public_host:
        return s.preview_public_host
    return request.url.hostname or "127.0.0.1"


def _web_origin(request: Request) -> str:
    s = get_settings()
    if s.preview_web_origin:
        return s.preview_web_origin.rstrip("/")
    origin = request.headers.get("origin") or ""
    if origin:
        return origin.rstrip("/")
    host = request.headers.get("host") or request.url.netloc
    return f"http://{host}".rstrip("/")


@router.post("/threads/{thread_id}/preview/start")
async def start_fine_tune_preview(
    req_id: int,
    thread_id: int,
    body: FineTunePreviewIn,
    request: Request,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    req = await _get_req(db, req_id)
    _require_write(req, me)
    thread = await _get_thread(db, req_id, thread_id)
    try:
        return await ft.start_preview(
            db,
            req,
            thread,
            me,
            kind=body.kind,
            system_id=body.system_id,
            public_host=_public_host(request),
            web_origin=_web_origin(request),
        )
    except FineTuneError as e:
        raise _ft_error(e) from e


@router.post("/threads/{thread_id}/preview/stop")
async def stop_fine_tune_preview(
    req_id: int,
    thread_id: int,
    body: FineTunePreviewIn,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    req = await _get_req(db, req_id)
    _require_write(req, me)
    thread = await _get_thread(db, req_id, thread_id)
    previews = await ft.stop_preview_by_kind(
        db, req, thread, body.kind, system_id=body.system_id
    )
    await db.commit()
    return {"previews": previews}


@router.post("/threads/{thread_id}/preview/api-call")
async def fine_tune_preview_api_call(
    req_id: int,
    thread_id: int,
    body: FineTuneApiCallIn,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    req = await _get_req(db, req_id)
    _require_write(req, me)
    thread = await _get_thread(db, req_id, thread_id)
    try:
        return await ft.api_call_preview(
            db,
            req,
            thread,
            me,
            system_id=body.system_id,
            method=body.method,
            path=body.path,
            query=body.query,
            headers=body.headers,
            body=body.body,
            timeout_s=body.timeout_s,
        )
    except FineTuneError as e:
        raise _ft_error(e) from e


# ---------------------------------------------------------------------------
# SSE：先回放历史，再实时推该线程的 ft_* 帧
# ---------------------------------------------------------------------------


@router.get("/threads/{thread_id}/stream")
async def fine_tune_stream(
    req_id: int,
    thread_id: int,
    authorization: str = Header(default=""),
) -> StreamingResponse:
    async with sessionmaker()() as db:
        me = await current_person(authorization=authorization, db=db)
        await _get_req(db, req_id)
        thread = await _get_thread(db, req_id, thread_id)
        tid_req = thread.requirement_id

    async def gen():
        q = bus.subscribe(req_id)
        try:
            async with sessionmaker()() as db:
                thread = await db.get(FineTuneThread, thread_id)
                if not thread:
                    yield f"data: {json.dumps({'type': 'error', 'error': '线程不存在'})}\n\n"
                    return
                detail = await ft.thread_detail(db, thread)
                # 断线重连时本轮可能还在跑：把已产生的过程事件随 ready 补发
                pending: list[dict] = []
                running_turn = next(
                    (t for t in detail["turns"] if t["role"] == "user" and t["status"] == "running"),
                    None,
                )
                if running_turn:
                    pending = running_turn.get("events") or []
                yield f"data: {json.dumps({'type': 'ready', 'thread': detail, 'pending_events': pending}, ensure_ascii=False)}\n\n"
            while True:
                try:
                    evt = await asyncio.wait_for(q.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if not evt.get("fine_tune"):
                    continue
                if evt.get("thread_id") != thread_id:
                    continue
                yield f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"
        finally:
            bus.unsubscribe(req_id, q)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache"},
    )
