"""runner 侧 API：心跳 / 长轮询领任务 / 事件回传 / 结果回传。

这是任务闭环的心脏：
- /next 认领 plan_turn 时立刻把粘性 runner 写回需求（关掉「第二轮落到别的节点丢会话」的竞态）
- /events 把 claude 归一化事件总线广播给 SSE 订阅者
- /result 收尾：plan_turn 落 PlanMessage；dev_task 建 MR + octo @下发人
"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import timezone
from urllib.parse import quote

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..bus import bus
from ..autoflow import try_autoflow
from .. import fine_tune as ft
from ..bug_feedback import mr_target_branch
from ..config import get_settings
from ..db import get_db
from ..gitlab import GitlabClient, client_ctx
from ..jobs import FAILED_RETRY_MAX, _dispatch_dev_task, _gitlab, is_retryable_dev_error
from ..lease import forget as forget_task_lease, touch as touch_task_lease
from ..person_links import gitlab_username_for
from ..models import (
    DevGroup,
    DevTask,
    DevTaskEvent,
    EgmReport,
    FineTuneAttachment,
    FineTuneJob,
    MrReview,
    Person,
    PlanAttachment,
    PlanEvent,
    PlanReview,
    System,
    Requirement,
    RequirementDoc,
    RunnerNode,
    RunnerTask,
    PlanMessage,
    utcnow,
)
from ..notify import merge_mentions, notify, project_owners
from ..queue import claim_next
from ..schemas import TaskEventIn, TaskResultIn

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/runner", tags=["runner-protocol"])

# git clone/push 失败信息里带 oauth2:<token>@ 形式的完整远端 URL，入库/通知前必须抹掉
_TOKEN_IN_URL_RE = re.compile(r"(oauth2:)[^@\s]+@")


def scrub_token(s: str | None) -> str | None:
    return _TOKEN_IN_URL_RE.sub(r"\1***@", s) if s else s


def _is_token_tick(evt: dict) -> bool:
    """逐 token 的用量计量事件：一次开发任务能刷出上万条，对开发任务全程留痕是纯噪声。"""
    return evt.get("kind") == "raw" and (evt.get("event") or {}).get("subtype") == "thinking_tokens"


# plan 会话回放要跳过的 system 事件：逐 token 计量会刷爆表，init 只是会话元信息
# （工具清单/模型/工作目录），每次开新会话都来一条，对回看执行过程没有价值。
_PLAN_NOISE = {"thinking_tokens", "init"}


async def _auth_node(
    authorization: str = Header(default=""), db: AsyncSession = Depends(get_db)
) -> RunnerNode:
    token = authorization.removeprefix("Bearer ").strip()
    if not token:
        raise HTTPException(401, "缺少 runner token")
    h = hashlib.sha256(token.encode()).hexdigest()
    node = await db.scalar(select(RunnerNode).where(RunnerNode.token_hash == h))
    if not node:
        raise HTTPException(401, "runner token 无效")
    return node


@router.post("/heartbeat")
async def heartbeat(
    node: RunnerNode = Depends(_auth_node), db: AsyncSession = Depends(get_db)
) -> dict:
    node.last_heartbeat = utcnow()
    node.status = "online"
    await db.commit()
    return {"ok": True}


@router.get("/next")
async def next_task(
    request: Request,
    wait: float = 25.0,
    x_runner_boot: str = Header(default="", alias="X-Runner-Boot"),
    node: RunnerNode = Depends(_auth_node),
    db: AsyncSession = Depends(get_db),
) -> dict:
    async def alive() -> bool:
        return not await request.is_disconnected()

    # 长轮询本身就是存活信号：刚启动、还没发第一次心跳的节点也能立刻接单
    node.last_heartbeat = utcnow()
    node.status = "online"
    await db.commit()
    # runner 每次领任务前都会先到这里：顺手收掉上一进程遗留的 running
    if x_runner_boot:
        await _fail_orphan_tasks(db, node.id, x_runner_boot)

    claimed = await claim_next(
        node.id, wait_s=min(wait, 50.0), alive=alive, boot_id=x_runner_boot
    )
    if not claimed:
        return {"task": None}
    task_id = claimed["id"]
    queue_wait: float | None = None
    # plan_turn 粘性：认领即固化 runner，后续轮次只会派到本节点
    if claimed["type"] == "plan_turn":
        t = await db.get(RunnerTask, task_id)
        if t and t.enqueued_at and t.claimed_at:
            # 排队时长在这里算：两端时钟未必一致（runner 可能在另一台机器上），
            # 只有 API 侧同时看得到 enqueued_at 和 claimed_at。
            # SQLite 读回 naive、PG 读回 aware，补齐 UTC 再相减
            enq, clm = t.enqueued_at, t.claimed_at
            if enq.tzinfo is None:
                enq = enq.replace(tzinfo=timezone.utc)
            if clm.tzinfo is None:
                clm = clm.replace(tzinfo=timezone.utc)
            queue_wait = max(0.0, round((clm - enq).total_seconds(), 3))
        if t and t.requirement_id:
            req = await db.get(Requirement, t.requirement_id)
            if req and not req.plan_runner_id:
                req.plan_runner_id = node.id
        if t:
            t.status = "running"
        await db.commit()
    elif claimed["type"] == "dev_task" and claimed["payload"].get("dev_task_id"):
        # 任务池抢单：谁认领谁干活，DevTask 状态随之可见
        dev = await db.get(DevTask, claimed["payload"]["dev_task_id"])
        if dev and dev.status == "queued":
            dev.status = "running"
            await db.commit()
    elif claimed["type"] == "fine_tune_turn" and claimed["payload"].get("fine_tune_job_id"):
        job = await db.get(FineTuneJob, int(claimed["payload"]["fine_tune_job_id"]))
        if job and job.status == "queued":
            job.status = "running"
            await db.commit()
    task = {"id": task_id, "type": claimed["type"], "payload": claimed["payload"]}
    if queue_wait is not None:
        task["queue_wait"] = queue_wait
    return {"task": task}


def _pub(req_id: int, event: dict) -> None:
    bus.publish(req_id, event)


@router.get("/requirements/{req_id}/docs/{doc_id}/raw")
async def get_doc_raw(
    req_id: int,
    doc_id: int,
    node: RunnerNode = Depends(_auth_node),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """runner 下载需求文档原始字节（由模型用 document skills 解析读取）。"""
    doc = await db.get(RequirementDoc, doc_id)
    if not doc or doc.requirement_id != req_id:
        raise HTTPException(404, "文档不存在")
    # 文件名常含中文，HTTP 头只允许 latin-1 → RFC 5987 编码，否则 500
    fn = quote(doc.filename)
    return Response(
        doc.content,
        media_type="application/octet-stream",
        headers={"content-disposition": f"attachment; filename*=UTF-8''{fn}"},
    )


@router.get("/requirements/{req_id}/fine-tune/attachments/{att_id}/raw")
async def get_fine_tune_attachment_raw(
    req_id: int,
    att_id: int,
    node: RunnerNode = Depends(_auth_node),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """runner 下载微调附件/标注截图原始字节。"""
    att = await db.get(FineTuneAttachment, att_id)
    if not att or att.requirement_id != req_id:
        raise HTTPException(404, "附件不存在")
    fn = quote(att.filename)
    return Response(
        att.content,
        media_type=att.mime or "application/octet-stream",
        headers={"content-disposition": f"attachment; filename*=UTF-8''{fn}"},
    )


@router.get("/requirements/{req_id}/attachments/{att_id}/raw")
async def get_attachment_raw(
    req_id: int,
    att_id: int,
    node: RunnerNode = Depends(_auth_node),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """runner 下载对话附件原始字节（落盘目录已加入模型可读范围，图片可直接 Read）。"""
    att = await db.get(PlanAttachment, att_id)
    if not att or att.requirement_id != req_id:
        raise HTTPException(404, "附件不存在")
    fn = quote(att.filename)
    return Response(
        att.content,
        media_type=att.mime or "application/octet-stream",
        headers={"content-disposition": f"attachment; filename*=UTF-8''{fn}"},
    )


@router.post("/tasks/{task_id}/events")
async def post_events(
    task_id: int,
    body: TaskEventIn,
    node: RunnerNode = Depends(_auth_node),
    db: AsyncSession = Depends(get_db),
) -> dict:
    task = await db.get(RunnerTask, task_id)
    if not task or task.runner_id != node.id:
        raise HTTPException(404, "任务不存在或不属于该节点")
    # runner 仍在持续上报事件 → 续约，僵死任务兜底扫描不会误伤
    touch_task_lease(task.id)
    if task.type == "fine_tune_turn":
        await ft.append_events(db, task, body.events)
        await db.commit()
        return {"ok": True}
    if task.type == "preview_start":
        await ft.apply_preview_progress(db, task, body.events)
        await db.commit()
        return {"ok": True}
    if task.type == "preview_stop":
        return {"ok": True}
    # plan 直播帧带模式，SSE 据此只推给同模式的订阅者
    plan_mode = (task.payload or {}).get("mode", "plan")
    # dev_task 全过程落库留痕（SSE 只在直播时可见，回看靠这张表）。
    # 逐 token 的 thinking_tokens 是计量噪声，一个任务能刷出上万条，落库会把
    # 进展页灌爆（事件上限内全是它，真正的工具调用反而被截掉），直接丢弃。
    if task.dev_task_id:
        base = (
            await db.scalar(
                select(func.max(DevTaskEvent.seq)).where(DevTaskEvent.dev_task_id == task.dev_task_id)
            )
            or 0
        )
        for evt in body.events:
            if _is_token_tick(evt):
                continue
            base += 1
            db.add(
                DevTaskEvent(
                    dev_task_id=task.dev_task_id,
                    seq=base,
                    kind=str(evt.get("kind", "raw"))[:16],
                    payload=evt,
                )
            )
        await db.commit()
    if not task.requirement_id:
        return {"ok": True}
    # plan 会话的过程（思考/工具链/子代理进度）也要落库：SSE 只在直播时可见，
    # 刷新后思考链得靠回放。只存前端要用的事件：逐 token 计量、system 摘要
    # 这类直播噪声/一次性事件不入库。
    if not task.dev_task_id:
        seq = (
            await db.scalar(select(func.max(PlanEvent.seq)).where(PlanEvent.runner_task_id == task.id))
            or 0
        )
        for evt in body.events:
            kind = evt.get("kind")
            if kind in ("thinking", "tool_use", "tool_result", "usage") and not evt.get("parent"):
                payload = evt
            elif kind == "raw" and (evt.get("event") or {}).get("subtype") not in _PLAN_NOISE:
                # 原始事件按前端 plan_raw 的形状存内层 event，回放与直播同构。
                # 除逐 token 计量/会话元信息这类噪声外都留：子任务、压缩、重试、
                # 拒答都是用户想回看的执行痕迹，只存 task_progress 会让刷新后凭空消失
                payload = evt.get("event") or {}
                payload["kind"] = "raw"  # 回放要能分清归一化块与 system 事件
            else:
                continue
            seq += 1
            db.add(
                PlanEvent(
                    requirement_id=task.requirement_id,
                    runner_task_id=task.id,
                    seq=seq,
                    kind=str(kind)[:16],
                    payload=payload,
                )
            )
        await db.commit()
    for evt in body.events:
        if task.dev_task_id and _is_token_tick(evt):
            continue
        kind = evt.get("kind")
        if kind in ("text_delta", "thinking_delta"):
            # 增量帧：主会话正文进打字机气泡，思考（及子代理增量）进过程链。
            # 整块事件随后还会到，带 streamed 标记，直播这里跳过避免重复
            if kind == "text_delta" and not evt.get("parent"):
                _pub(task.requirement_id, {"type": "plan_text", "text": evt.get("text", ""), "mode": plan_mode})
            elif not task.dev_task_id:
                _pub(task.requirement_id, {"type": "plan_raw", "event": evt, "mode": plan_mode})
            continue
        if kind == "text" and not evt.get("parent"):
            # plan 直播气泡只吃主会话文本；逐帧下发过的整块不再重复
            if not evt.get("streamed"):
                _pub(task.requirement_id, {"type": "plan_text", "text": evt.get("text", ""), "mode": plan_mode})
        elif kind == "text" and not task.dev_task_id:
            # 子 agent 正文不并进主气泡，交给前端挂到派发它的 Agent 节点里
            if not evt.get("streamed"):
                _pub(task.requirement_id, {"type": "plan_raw", "event": evt, "mode": plan_mode})
        elif kind == "raw":
            # 原始流事件：开发任务走 live 频道；plan 任务（thinking_tokens 计量、
            # task_progress 子代理进度）走 plan 频道，前端渲染思考块+子代理进展
            if task.dev_task_id:
                _pub(task.requirement_id, {"type": "dev_raw", "task_id": task_id, "event": evt.get("event", {})})
            else:
                _pub(task.requirement_id, {"type": "plan_raw", "event": evt.get("event", {}), "mode": plan_mode})
        elif kind == "usage":
            # 上下文环只服务需求对话：评审是独立零上下文的会话，不能覆盖主对话的用量
            if not task.dev_task_id and task.type == "plan_turn":
                _pub(
                    task.requirement_id,
                    {
                        "type": "plan_usage",
                        "usage": evt.get("usage") or {},
                        "window": evt.get("window") or 0,
                        "mode": plan_mode,
                    },
                )
        elif kind != "result" and task.dev_task_id:
            # thinking / tool_use / tool_result：开发任务的过程细节也走 live 频道
            _pub(task.requirement_id, {"type": "dev_raw", "task_id": task_id, "event": evt})
        elif kind in ("thinking", "tool_use", "tool_result"):
            # plan 会话过程（含子 agent，事件自带 parent）直播；前端按 parent 分包，
            # 主链只留一个 Agent 节点，子事件嵌在里面。
            # 逐帧下发过的思考块只落库回放，直播跳过避免长出第二个节点
            if kind == "thinking" and evt.get("streamed"):
                continue
            _pub(task.requirement_id, {"type": "plan_raw", "event": evt, "mode": plan_mode})
    return {"ok": True}


@router.get("/tasks/{task_id}/state")
async def task_state(
    task_id: int, node: RunnerNode = Depends(_auth_node), db: AsyncSession = Depends(get_db)
) -> dict:
    """runner 执行期间轮询：看到 cancelled 就自己杀掉 claude 子进程。"""
    task = await db.get(RunnerTask, task_id)
    if not task or task.runner_id != node.id:
        raise HTTPException(404, "任务不存在或不属于该节点")
    # 执行期间 runner 每秒轮询这里 → 续约；停止轮询（崩溃/失联）后租约到期由兜底扫描收尾
    touch_task_lease(task.id)
    return {"status": task.status}


async def _apply_result(db: AsyncSession, task: RunnerTask, body: TaskResultIn) -> None:
    """按任务类型收尾：post_result 与「runner 重启清理」共用，保证两边动作一致。"""
    if task.type == "plan_turn":
        await _finish_plan_turn(db, task, body)
    elif task.type == "dev_task":
        await _finish_dev_task(db, task, body)
    elif task.type == "mr_review":
        await _finish_mr_review(db, task, body)
    elif task.type == "egm_review":
        await _finish_egm_review(db, task, body)
    elif task.type == "egm_job":
        await _finish_egm_job(db, task, body)
    elif task.type == "fine_tune_turn":
        await ft.finish_fine_tune_job(
            db, task, status=task.status, data=body.data or {}, error=body.error
        )
    elif task.type in ("preview_start", "preview_stop"):
        await ft.finish_preview_task(
            db, task, status=task.status, data=body.data or {}, error=body.error
        )


_ORPHAN_ERROR = "runner 重启，任务中断，请重试本轮"
# 方案评审因 runner 重启中断时的自动回队上限：初次 + 最多 2 次重试
_ORPHAN_REVIEW_RETRY_MAX = 2


async def _fail_orphan_tasks(db: AsyncSession, node_id: int, boot_id: str) -> int:
    """收掉本节点上一个 runner 进程遗留的 claimed/running 任务。

    同名 runner 重启会复用同一 node 行，requeue_dead_nodes 按心跳判活扫不到它们。
    认领时把 boot_id 写进任务，这里只挑 boot 不同（或旧版 runner 没写）的任务：
    重复调用幂等，也不会误伤本进程刚认领、正在执行的任务。
    非开发任务默认选 failed 而不是重新入队：被打断的轮次没有结果，plan_turn 还可能已经
    半写了会话，自动重跑会重复烧模型；明确失败让用户决定是否重试更可控。
    egm_review（Goldfish 方案评审）例外：独立只读 worktree 重跑安全，原地回队
    （保留同一 runner_task id 供 plan_review.runner_task_id 关联），重试次数记在
    payload._orphan_retries，超过 _ORPHAN_REVIEW_RETRY_MAX 才标 failed 走现有收尾通知。
    dev_task 可重入：标 failed 后按重试上限走 _dispatch_dev_task 自动重新入队；
    重新入队带 resume=True 且不消耗 retry_count（进程重启属于平台中断，不是任务自身失败），
    runner 端保留现有 worktree/进度继续执行。
    """
    rows = (
        await db.scalars(
            select(RunnerTask).where(
                RunnerTask.runner_id == node_id,
                RunnerTask.status.in_(("claimed", "running")),
                or_(RunnerTask.runner_boot_id.is_(None), RunnerTask.runner_boot_id != boot_id),
            )
        )
    ).all()
    if not rows:
        return 0
    body = TaskResultIn(status="failed", error=_ORPHAN_ERROR)
    retry_dev_ids: list[int] = []
    requeued_reviews = 0
    for task in rows:
        payload = task.payload or {}
        if task.type == "egm_review":
            retries = int(payload.get("_orphan_retries") or 0)
            if retries < _ORPHAN_REVIEW_RETRY_MAX:
                task.payload = {**payload, "_orphan_retries": retries + 1}
                task.status = "queued"
                task.runner_id = None
                task.runner_boot_id = None
                task.claimed_at = None
                task.finished_at = None
                task.error = None
                review_id = payload.get("egm_review_id")
                review = await db.get(PlanReview, review_id) if review_id else None
                if review:
                    review.status = "running"
                    review.report_md = None
                    review.findings = None
                requeued_reviews += 1
                continue
        task.status = "failed"
        task.error = _ORPHAN_ERROR
        task.finished_at = utcnow()
        if task.type == "dev_task":
            dev_id = task.dev_task_id or (task.payload or {}).get("dev_task_id")
            if dev_id:
                task.dev_task_id = int(dev_id)
                retry_dev_ids.append(task.dev_task_id)
        await _apply_result(db, task, body)
    await db.commit()
    retried = 0
    for dev_id in retry_dev_ids:
        dev = await db.get(DevTask, dev_id)
        if not dev or dev.status != "failed" or dev.retry_count >= FAILED_RETRY_MAX:
            continue
        if (
            await _dispatch_dev_task(
                db, dev.id, from_status="failed", inc_retry=False, resume=True
            )
            == "succeeded"
        ):
            retried += 1
    log.warning(
        "runner %s boot %s: handled %d orphan task(s), requeued %d egm review(s), requeued %d dev task(s)",
        node_id, boot_id, len(rows), requeued_reviews, retried,
    )
    return len(rows)


@router.post("/tasks/{task_id}/result")
async def post_result(
    task_id: int,
    body: TaskResultIn,
    node: RunnerNode = Depends(_auth_node),
    db: AsyncSession = Depends(get_db),
) -> dict:
    task = await db.get(RunnerTask, task_id)
    if not task or task.runner_id != node.id:
        raise HTTPException(404, "任务不存在或不属于该节点")
    # 已被用户停止：停止接口已落好消息，迟到的结果不再覆盖
    if task.status == "cancelled":
        forget_task_lease(task.id)
        return {"ok": True}
    # 已是终态（done/failed）：runner 对同一结果的重试投递必须幂等，
    # 不重复走收尾（否则会重复建 MR / 重复发通知/消息）；不同结果的迟到上报也不覆盖终态
    if task.status in ("done", "failed"):
        forget_task_lease(task.id)
        log.info("ignore duplicate result for terminal task %s (status=%s)", task.id, task.status)
        return {"ok": True}
    task.status = "done" if body.status == "done" else "failed"
    task.error = body.error
    task.finished_at = utcnow()
    forget_task_lease(task.id)
    await _apply_result(db, task, body)
    await db.commit()
    return {"ok": True}


async def _bind_plan_events(db: AsyncSession, task: RunnerTask, msg: PlanMessage) -> list[dict]:
    """把本回合的过程事件挂到 assistant 消息上，返回给前端随消息回放。"""
    await db.execute(
        update(PlanEvent)
        .where(PlanEvent.runner_task_id == task.id, PlanEvent.message_id.is_(None))
        .values(message_id=msg.id)
    )
    rows = (
        await db.scalars(select(PlanEvent).where(PlanEvent.message_id == msg.id).order_by(PlanEvent.seq))
    ).all()
    return [r.payload for r in rows]


async def _finish_plan_turn(db: AsyncSession, task: RunnerTask, body: TaskResultIn) -> None:
    req = await db.get(Requirement, task.requirement_id) if task.requirement_id else None
    if not req:
        return
    mode = (task.payload or {}).get("mode", "plan")
    egm_used = bool((body.data or {}).get("egm"))
    if body.status == "done":
        text = body.data.get("text", "")
        draft = (
            body.data.get("design_draft") or body.data.get("plan_file_text") or ""
        ).strip()
        if draft and "<!-- vega:plan:begin -->" not in text:
            # EGM 把方案写在 design_draft.md 里；平台包成方案块，「采用此方案」流程不变
            block = f"<!-- vega:plan:begin -->\n{draft}\n<!-- vega:plan:end -->"
            text = f"{text}\n\n{block}" if text.strip() else block
        msg = PlanMessage(
            requirement_id=req.id, role="assistant", content=text, mode=mode, egm=egm_used
        )
        db.add(msg)
        # 不自动成版：AI 只在交出方案时用标记包住正文，人点「采用此方案」才建 PlanVersion
        await db.flush()
        events = await _bind_plan_events(db, task, msg)
        _pub(
            req.id,
            {
                "type": "plan_done",
                "message": {"id": msg.id, "role": "assistant", "content": text, "mode": mode, "events": events},
            },
        )
        # 返工轮：自动成版并送复审，不需要人再点「采用」
        try:
            from ..rework import on_plan_turn_done

            await on_plan_turn_done(db, req, text, task.payload or {})
        except Exception:  # noqa: BLE001 自动链路失败不吞本轮消息
            log.warning("rework plan turn failed for req %s", req.id, exc_info=True)
    else:
        # 失败也落 assistant 消息：SSE 只在失败瞬间在线才收得到 plan_error，
        # 不落库的话重放里最后一条永远是 user，前端 busy 永不清（页面像卡死）
        text = f"⚠️ 本轮生成失败：{body.error or '执行失败'}"
        msg = PlanMessage(
            requirement_id=req.id, role="assistant", content=text, mode=mode, egm=egm_used
        )
        db.add(msg)
        await db.flush()
        events = await _bind_plan_events(db, task, msg)
        _pub(
            req.id,
            {
                "type": "plan_done",
                "message": {"id": msg.id, "role": "assistant", "content": text, "mode": mode, "events": events},
            },
        )


def _review_payload(review: PlanReview, task: RunnerTask | None = None) -> dict:
    mode = "light"
    runner_task_id = review.runner_task_id
    if task is not None:
        mode = (getattr(task, "payload", None) or {}).get("review_mode") or "light"
        runner_task_id = getattr(task, "id", None) or runner_task_id
    return {
        "id": review.id,
        "requirement_id": review.requirement_id,
        "plan_version_id": review.plan_version_id,
        "status": review.status,
        "report_md": review.report_md,
        "blockers": review.blocker_count,
        "findings": review.findings or [],
        "mode": mode,
        "runner_task_id": runner_task_id,
        "created_at": str(review.created_at) if review.created_at else None,
    }


# EGM 合并报告模板：`### [Issue Name] - Severity: [Blocker | Major | Nit]`
_FINDING_RE = re.compile(
    r"^#{2,6}\s*(?P<title>.+?)\s*[-–—]\s*\**Severity\**\s*:\s*\[?\s*\**\s*(?P<sev>Blocker|Major|Nit)\b",
    re.MULTILINE | re.IGNORECASE,
)
# 报告没按模板出标题时，退化成按严重度标记计数（🔴 Blocker / 🟡 Major / 🟢 Nit）
# 兼容旧 EGM 报告里的复数标题（如「## 2. 🔴 Blockers（3 项合并去重后）」）
_EMOJI_SEVERITIES = {"🔴": "Blocker", "🟡": "Major", "🟢": "Nit"}
_SEVERITY_WORDS = (("blocker", "Blocker"), ("major", "Major"), ("nit", "Nit"))
# 条目下的字段：`* **Affected Scope:** ...`，值可能跨行，到下一个带标签的 bullet 为止
_FIELD_TPL = (
    r"^[*-]\s*\**\s*%s\s*\**\s*:\s*\**\s*(?P<v>.*?)"
    r"(?=\n\s*[*-]\s*\**\s*[A-Za-z][^\n:*]{0,40}\**\s*:|\Z)"
)


def _field(block: str, label: str) -> str:
    hit = re.search(
        _FIELD_TPL % re.escape(label), block, re.MULTILINE | re.DOTALL | re.IGNORECASE
    )
    return " ".join(hit.group("v").split()) if hit else ""


# 轻量评审报告：`## 阻塞项` 一节，条目一般以 `- **位置**：…` 开头，
# 后续字段（问题 / 为什么 / 怎么改）可能换行、缩进或用分号写在同一行。
# 这里全部用线性字符串扫描（避免正则回溯/ReDoS，CodeQL 要求）。
_LIGHT_FIELD_DEFS: dict[str, tuple[str, ...]] = {
    "title": ("标题", "title"),
    "location": ("位置", "location"),
    "problem": ("问题", "problem", "描述"),
    "why": ("为什么", "原因", "why"),
    "fix": ("怎么改", "修复建议", "建议修复", "建议", "fix", "recommendation"),
}
_LIGHT_LABEL_SCAN = sorted(
    ((label.lower(), key) for key, labels in _LIGHT_FIELD_DEFS.items() for label in labels),
    key=lambda item: len(item[0]),
    reverse=True,
)
_LIGHT_EMPTY_VALUES = {
    "无",
    "无阻塞项",
    "无阻塞",
    "无问题",
    "没有",
    "没有阻塞项",
    "没有阻塞",
    "none",
    "n/a",
    "na",
    "nil",
}


def _normalize_structured_findings(raw: object) -> list[dict] | None:
    """校验 findings.json / data.findings 并补齐标准字段；无条件视为 Blocker。"""
    if isinstance(raw, dict):
        raw = raw.get("blockers")
    if not isinstance(raw, list) or any(not isinstance(item, dict) for item in raw):
        return None
    rows: list[dict] = []
    for item in raw:
        title = str(item.get("title") or "").strip()
        scope = str(item.get("location") or item.get("scope") or "").strip()
        problem = str(item.get("problem") or item.get("description") or "").strip()
        why = str(item.get("why") or "").strip()
        fix = str(item.get("fix") or item.get("recommendation") or "").strip()
        description = problem
        if why and why not in problem:
            description = f"{problem}\n原因：{why}" if problem else why
        rows.append(
            {
                "title": title,
                "severity": "Blocker",
                "scope": scope,
                "description": description,
                "recommendation": fix,
            }
        )
    return rows


def _heading_level(line: str) -> tuple[int, str] | None:
    s = line.strip()
    hashes = len(s) - len(s.lstrip("#"))
    if not 1 <= hashes <= 6:
        return None
    rest = s[hashes:]
    if rest[:1] in (" ", "\t"):
        return hashes, rest.strip()
    return None


def _light_blockers_body(text: str) -> str | None:
    """取 `## 阻塞项` 一节正文；没有该标题返回 None（区别于「明确无阻塞」）。"""
    lines = text.splitlines()
    start_idx = -1
    level = 0
    for i, line in enumerate(lines):
        s = line.strip()
        hashes = len(s) - len(s.lstrip("#"))
        if not 1 <= hashes <= 6:
            continue
        title = s[hashes:].strip().rstrip(":：").strip()
        if title == "阻塞项":
            start_idx, level = i, hashes
            break
    if start_idx < 0:
        return None
    end_idx = len(lines)
    for j in range(start_idx + 1, len(lines)):
        hit = _heading_level(lines[j])
        if hit is not None and hit[0] <= level:
            end_idx = j
            break
    return "\n".join(lines[start_idx + 1 : end_idx])


def _strip_list_marker(line: str) -> str:
    s = line.strip()
    if s[:1] in ("-", "*", "+"):
        return s[1:].lstrip()
    i = 0
    while i < len(s) and s[i].isdigit():
        i += 1
    if i > 0 and i < len(s) and s[i] in ".、)":
        return s[i + 1 :].lstrip()
    return s


def _light_section_is_empty(body: str) -> bool:
    lines: list[str] = []
    for raw in body.splitlines():
        s = _strip_list_marker(raw).strip().strip("*_` ")
        if s:
            lines.append(s)
    if not lines:
        return True
    return all(
        s.strip("。.：:；;()（）[]【】 ").lower() in _LIGHT_EMPTY_VALUES for s in lines
    )


def _parse_bullet(line: str) -> tuple[int, str] | None:
    indent = 0
    i = 0
    while i < len(line) and line[i] in " \t":
        indent = indent + 4 - (indent % 4) if line[i] == "\t" else indent + 1
        i += 1
    if i >= len(line):
        return None
    if line[i] in "-*+":
        j = i + 1
        if j >= len(line) or line[j] not in " \t":
            return None
        while j < len(line) and line[j] in " \t":
            j += 1
        return indent, line[j:].strip()
    if line[i].isdigit():
        j = i
        while j < len(line) and line[j].isdigit():
            j += 1
        if j < len(line) and line[j] in ".、)":
            k = j + 1
            if k < len(line) and line[k] in " \t":
                while k < len(line) and line[k] in " \t":
                    k += 1
                return indent, line[k:].strip()
    return None


def _parse_subheading(line: str) -> str | None:
    s = line.strip()
    hashes = len(s) - len(s.lstrip("#"))
    if 3 <= hashes <= 6:
        rest = s[hashes:]
        if rest[:1] in (" ", "\t") and rest.strip():
            return rest.strip()
    return None


def _match_label_prefix(text: str, start: int) -> tuple[str, int] | None:
    """匹配从 start 开始的「标签：」（允许前导空格/bullet/加粗），返回 (key, 值起点)。"""
    n = len(text)
    i = start
    while i < n and text[i] in " \t":
        i += 1
    if i < n and text[i] in "-*+" and i + 1 < n and text[i + 1] in " \t":
        i += 1
        while i < n and text[i] in " \t":
            i += 1
    if text.startswith(("**", "__"), i):
        i += 2
        while i < n and text[i] in " \t":
            i += 1
    low = text[i:].lower()
    for label_low, key in _LIGHT_LABEL_SCAN:
        if not low.startswith(label_low):
            continue
        j = i + len(label_low)
        while j < n and text[j] in " \t":
            j += 1
        if text.startswith(("**", "__"), j):
            j += 2
            while j < n and text[j] in " \t":
                j += 1
        if j < n and text[j] in ":：":
            return key, j + 1
    return None


def _starts_location(content: str) -> bool:
    hit = _match_label_prefix(content, 0)
    return hit is not None and hit[0] == "location"


def _find_label_matches(text: str) -> list[tuple[int, int, str]]:
    """线性扫描条目里的字段标签，返回 [(标签起始位置, 值起点, key)]。"""
    matches: list[tuple[int, int, str]] = []
    n = len(text)
    i = 0
    while i < n:
        valid = i == 0
        if not valid and text[i - 1] in "\n;；|｜":
            valid = True
        elif not valid and text[i - 1] in " \t":
            k = i - 1
            while k >= 0 and text[k] in " \t":
                k -= 1
            if i - k - 1 >= 2:
                valid = True
            elif (
                k >= 0
                and text[k] in "-*+"
                and (k == 0 or text[k - 1] in "\n;；|｜ \t")
            ):
                valid = True
        if (
            not valid
            and text[i] in "-*+"
            and i > 0
            and text[i - 1] in " \t"
            and i + 1 < n
            and text[i + 1] in " \t"
        ):
            valid = True
        if valid:
            hit = _match_label_prefix(text, i)
            if hit is not None:
                key, value_start = hit
                matches.append((i, value_start, key))
                i = value_start
                continue
        i += 1
    return matches


def _paragraph_blocks(lines: list[str]) -> list[str]:
    blocks: list[str] = []
    cur: list[str] = []
    for line in lines:
        if line.strip():
            cur.append(line)
        elif cur:
            blocks.append("\n".join(cur).strip())
            cur = []
    if cur:
        blocks.append("\n".join(cur).strip())
    return [b for b in blocks if b]


def _split_light_entries(body: str) -> list[str]:
    raw_lines = body.splitlines()
    if not any(_parse_bullet(ln) is not None for ln in raw_lines):
        return _paragraph_blocks(raw_lines)
    entries: list[str] = []
    cur: list[str] = []
    top_indent: int | None = None

    def flush() -> None:
        nonlocal cur
        if cur and any(x.strip() for x in cur):
            entries.append("\n".join(cur).strip())
        cur = []

    for raw in raw_lines:
        if not raw.strip():
            if cur:
                cur.append("")
            continue
        sub = _parse_subheading(raw)
        if sub is not None:
            flush()
            cur = [sub]
            top_indent = 0
            continue
        bullet = _parse_bullet(raw)
        if bullet is not None:
            indent, content = bullet
            starts_loc = _starts_location(content)
            starts_field = _match_label_prefix(content, 0) is not None
            if not cur:
                cur, top_indent = [content], indent
            elif starts_loc or (
                not starts_field and (top_indent is None or indent <= top_indent)
            ):
                flush()
                cur, top_indent = [content], indent
            else:
                cur.append(content)
            continue
        if cur:
            cur.append(raw.strip())
        else:
            cur, top_indent = [raw.strip()], 0
    flush()
    return entries


def _parse_light_entry(entry: str) -> dict:
    matches = _find_label_matches(entry)
    fields: dict[str, str] = {}
    for i, (_start, value_start, key) in enumerate(matches):
        if key in fields:
            continue
        end = matches[i + 1][0] if i + 1 < len(matches) else len(entry)
        val = entry[value_start:end].strip().strip(";；|｜ ")
        fields[key] = " ".join(val.split())
    problem = fields.get("problem", "")
    location = fields.get("location", "")
    why = fields.get("why", "")
    fix = fields.get("fix", "")
    title = fields.get("title", "")
    if not title:
        if problem:
            title = re.split(r"[。.！!？?\n]", problem, maxsplit=1)[0].strip()[:80]
        elif location:
            title = location[:80]
        else:
            cleaned = _strip_list_marker(entry.strip())
            title = " ".join(cleaned.split())[:80] or "阻塞项"
    description = problem
    if why and why not in problem:
        description = f"{problem}\n原因：{why}" if problem else why
    if not description:
        description = " ".join(entry.split())
    return {
        "title": title,
        "severity": "Blocker",
        "scope": location,
        "description": description,
        "recommendation": fix,
    }


def _emoji_marker_findings(text: str) -> list[dict]:
    rows: list[dict] = []
    n = len(text)
    i = 0
    while i < n:
        severity = _EMOJI_SEVERITIES.get(text[i])
        if severity is None:
            i += 1
            continue
        j = i + 1
        while j < n and text[j] in " \t\n\r*_":
            j += 1
        low = text[j:].lower()
        for word, canonical in _SEVERITY_WORDS:
            if not low.startswith(word):
                continue
            k = j + len(word)
            if k < n and text[k] in "sS":
                k += 1
            if k >= n or not (text[k].isalnum() or text[k] == "_"):
                rows.append({"title": "", "severity": canonical})
            break
        i = j if j > i else i + 1
    return rows


def parse_findings(report: str | None, structured: object = None) -> list[dict] | None:
    """解析评审结论；返回 None 表示报告无法识别（解析失败，绝不当通过）。

    优先级：结构化 findings（data.findings / findings.json 的 blockers）→
    轻量报告 `## 阻塞项` 一节（空/「无」= 明确无阻塞 []）→ EGM 标题格式 → emoji 标记兜底。
    """
    rows = _normalize_structured_findings(structured) if structured is not None else None
    if rows is not None:
        return rows
    text = report or ""
    light_body = _light_blockers_body(text)
    if light_body is not None:
        if _light_section_is_empty(light_body):
            return []
        return [_parse_light_entry(e) for e in _split_light_entries(light_body)]
    matches = list(_FINDING_RE.finditer(text))
    rows = []
    for i, m in enumerate(matches):
        block = text[m.end() : matches[i + 1].start() if i + 1 < len(matches) else len(text)]
        rows.append(
            {
                "title": m.group("title").strip(" *#"),
                "severity": m.group("sev").capitalize(),
                "scope": _field(block, "Affected Scope"),
                "description": _field(block, "Discrepancy Description"),
                "recommendation": _field(block, "Rationale & Recommendation"),
            }
        )
    if rows:
        return rows
    rows = _emoji_marker_findings(text)
    return rows or None


async def _finish_egm_review(db: AsyncSession, task: RunnerTask, body: TaskResultIn) -> None:
    """Goldfish 评审收尾：report 在 = done；不在 = incomplete，绝不算通过。

    light（单评委直评）解析不出结论按 incomplete 严格 fail-closed；
    EGM 完整评审保持旧行为：报告存在且 status=reviewed 即 done，解析不到条目时 findings=None。
    """
    payload = task.payload or {}
    review_id = payload.get("egm_review_id")
    # 缺省按 egm 兼容未带 review_mode 的历史任务
    mode = payload.get("review_mode") or "egm"
    review = await db.get(PlanReview, review_id) if review_id else None
    if not review:
        return
    parse_error = ""
    if body.status == "done":
        data = body.data or {}
        if data.get("status") == "reviewed":
            report = data.get("report_md") or ""
            parsed = parse_findings(report, data.get("findings"))
            if parsed is None and not report.strip():
                # 空报告绝不算通过（即使结构化 findings 缺省）；有结构化结果时不受 report_md 为空影响
                parse_error = "评审报告为空，无法判定评审结论"
                review.status = "incomplete"
                review.report_md = f"[{parse_error}]"
                review.findings = None
            elif mode == "light" and parsed is None:
                parse_error = (
                    "评审结果解析失败：既没有可用的结构化 findings，"
                    "报告中也找不到「## 阻塞项」章节或 EGM 评审条目"
                )
                review.status = "incomplete"
                review.report_md = f"{report}\n\n[{parse_error}]"
                review.findings = None
            else:
                review.status = "done"
                review.report_md = report
                review.findings = parsed or None
        else:
            review.status = "incomplete"
            review.report_md = data.get("report_md") or ""
            review.findings = None
    else:
        review.status = "failed"
        review.report_md = scrub_token(body.error or "执行失败")
    if review.status in ("incomplete", "failed"):
        head = "⚠️ Goldfish 评审未完成" if review.status == "incomplete" else "❌ Goldfish 评审失败"
        if parse_error:
            detail = parse_error + "\n可重新发起评审。"
        else:
            detail = ((review.report_md or "").strip()[:200] or "（无输出）") + "\n可重新发起评审。"
        await _notify_review(db, task, reason=f"egm_review_{review.status}", head=head, detail=detail)
    elif review.blocker_count:
        blockers = [
            f
            for f in (review.findings or [])
            if str((f or {}).get("severity") or "").lower() == "blocker"
        ]
        titles = "\n".join(f"- {f['title']}" for f in blockers if f.get("title"))
        await _notify_review(
            db,
            task,
            reason="egm_review_blockers",
            head=f"🔴 Goldfish 评审发现 {review.blocker_count} 个阻塞项",
            detail=(titles + "\n" if titles else "") + "在「评审报告」里查看，并按结论修订方案。",
        )
    try:
        from ..rework import on_review_done

        await on_review_done(db, review)
    except Exception:  # noqa: BLE001 返工回路失败不影响评审结论
        log.warning("rework review hook failed for %s", review.id, exc_info=True)
    if task.requirement_id:
        _pub(
            task.requirement_id,
            {"type": "plan_review_done", "mode": "plan", "review": _review_payload(review, task)},
        )


async def _notify_review(db: AsyncSession, task: RunnerTask, *, reason: str, head: str, detail: str) -> None:
    """评审结果要有人接：@ 认领人和系统负责人，避免自动跑完没人看。"""
    req = await db.get(Requirement, task.requirement_id) if task.requirement_id else None
    project = await db.get(System, req.system_id) if req else None
    group = await db.get(DevGroup, project.group_id) if project else None
    if not (req and project and group):
        return
    claimant = await db.get(Person, req.claimant_id) if req.claimant_id else None
    await notify(
        db,
        group,
        f"{head}：{req.code} {req.title}\n{detail}",
        reason=reason,
        mention=merge_mentions(claimant, *(await project_owners(db, project.id))),
    )


async def _finish_egm_job(db: AsyncSession, task: RunnerTask, body: TaskResultIn) -> None:
    p = task.payload or {}
    rep = await db.get(EgmReport, p.get("egm_job_id")) if p.get("egm_job_id") else None
    if not rep:
        return
    project = await db.get(System, rep.system_id)
    group = await db.get(DevGroup, project.group_id) if project else None
    owners = await project_owners(db, project.id) if project else []

    if body.status != "done":
        rep.status = "failed"
        rep.report_md = scrub_token(body.error or "执行失败")
        if group:
            await notify(
                db,
                group,
                f"❌ EGM {rep.kind} 执行失败：{rep.report_md[:200]}",
                reason="egm_job_failed",
                mention=merge_mentions(*owners),
            )
        return

    rep.status = "done"
    rep.report_md = body.data.get("report_md") or ""
    rep.branch = body.data.get("branch")

    # bootstrap 的分支由 runner 推上来，服务端确定性建 MR（与开发任务同一套 GitLab 客户端）
    if rep.kind == "bootstrap" and rep.branch and group and project:
        gl = _gitlab(group)
        if gl:
            reviewers = [
                u for u in [await gitlab_username_for(db, group, x) for x in owners] if u
            ]
            try:
                async with client_ctx() as client:
                    mr = await gl.create_mr(
                        client,
                        project.gitlab_project_id,
                        source=rep.branch,
                        target=project.default_branch,
                        title=f"docs: EGM bootstrap 生成目录 README（{project.path}）",
                        description="由经纬AI研发交付平台的 EGM bootstrap 生成，审阅后合入。\n\n🤖 Generated with 经纬AI研发交付平台",
                        assignee_usernames=reviewers,
                    )
                rep.mr_url = mr.get("web_url")
            except Exception as e:  # noqa: BLE001 MR 失败不推翻已推的分支
                log.warning("egm bootstrap MR failed for %s", project.path, exc_info=True)
                rep.report_md += f"\n\nMR 创建失败：{e}"
        await notify(
            db,
            group,
            f"📚 EGM bootstrap 完成：{project.path}\n分支 {rep.branch} → {project.default_branch}\n{rep.mr_url or ''}",
            reason="egm_bootstrap",
            mention=merge_mentions(*owners),
        )


async def _close_superseded_mrs(
    db: AsyncSession,
    gl: GitlabClient,
    client,
    req: Requirement,
    project: System,
    dev: DevTask,
    new_iid: int,
) -> None:
    """返工新 MR 建好后关闭同需求同仓旧 open MR（已 merged 不动；失败不推翻新 MR）。"""
    if not new_iid:
        return
    try:
        cond = DevTask.system_id == project.id
        if project.id == req.system_id:
            cond = or_(DevTask.system_id == project.id, DevTask.system_id.is_(None))
        old_tasks = (
            await db.scalars(
                select(DevTask).where(
                    DevTask.requirement_id == req.id,
                    cond,
                    DevTask.id != dev.id,
                    DevTask.mr_iid.is_not(None),
                    DevTask.mr_iid != new_iid,
                )
            )
        ).all()
        by_iid: dict[int, list[DevTask]] = {}
        for t in old_tasks:
            by_iid.setdefault(t.mr_iid, []).append(t)
        round_no = req.rework_round or 1
        for old_iid, tasks in by_iid.items():
            try:
                detail = await gl.mr_detail(client, project.gitlab_project_id, old_iid)
            except Exception:  # noqa: BLE001 查不到旧 MR 状态就跳过，不误关
                log.warning("查询旧 MR !%s 状态失败", old_iid, exc_info=True)
                continue
            if (detail or {}).get("state") != "opened":
                continue
            note = (
                f"⚠️ 已被返工新 MR !{new_iid} 取代（第 {round_no} 轮），本 MR 自动关闭。"
                f"superseded by !{new_iid}"
            )
            try:
                await gl.close_mr(client, project.gitlab_project_id, old_iid)
            except Exception:  # noqa: BLE001 关闭失败只告警，不推翻新 MR
                log.warning("关闭旧 MR !%s 失败（已被 !%s 取代）", old_iid, new_iid, exc_info=True)
                continue
            try:
                await gl.add_mr_note(client, project.gitlab_project_id, old_iid, note)
            except Exception:  # noqa: BLE001 note 失败不影响关闭结果
                log.warning("旧 MR !%s 写入取代说明失败", old_iid, exc_info=True)
            for t in tasks:
                t.error = f"已被 MR !{new_iid} 取代（返工）"
    except Exception:  # noqa: BLE001 旧 MR 清理是收尾增强，绝不影响新 MR 落库
        log.warning("关闭被取代的旧 MR 失败（新 MR !%s）", new_iid, exc_info=True)


async def _finish_dev_task(db: AsyncSession, task: RunnerTask, body: TaskResultIn) -> None:
    dev = await db.get(DevTask, task.dev_task_id) if task.dev_task_id else None
    req = await db.get(Requirement, dev.requirement_id) if dev else None
    if not dev or not req:
        return
    creator = await db.get(Person, dev.creator_id)
    # 多仓需求：任务归属仓（dev.system_id）可能不是需求主仓
    project = await db.get(System, dev.system_id or req.system_id)
    group = await db.get(DevGroup, project.group_id)
    # 任务创建人之外，项目负责人也要收到失败/MR 通知
    owners = await project_owners(db, project.id)
    # MR 审核人 = 项目负责人（用其绑定的 GitLab 账号），多个负责人都算上；
    # 一个都没有可用的账号再退回任务创建人
    reviewers = [u for u in [await gitlab_username_for(db, group, p) for p in owners] if u]
    if not reviewers and creator:
        uname = await gitlab_username_for(db, group, creator)
        if uname:
            reviewers = [uname]

    if body.status == "done" and body.data.get("status") == "no_change":
        # 方案明确本仓无改动：runner 未推送分支，直接收尾，不建 MR、不发失败告警
        dev.status = "done"
        dev.error = None
        log.info("dev task %s finished with no_change (project %s)", dev.code, project.path)
        return

    if body.status != "done" or body.data.get("status") != "pushed":
        dev.status = "failed"
        err_text = scrub_token(body.error or body.data.get("error") or "执行失败")
        if is_retryable_dev_error(err_text) and dev.retry_count >= FAILED_RETRY_MAX:
            err_text = f"{err_text}（已自动重试 {dev.retry_count} 次，达到上限，不再自动重试）"
        dev.error = err_text
        await notify(
            db,
            group,
            f"❌ 任务 {dev.code} 执行失败：{dev.error[:200]}\n需求 {req.code}《{req.title}》",
            reason="task_failed",
            mention=merge_mentions(creator, *owners),
        )
        return

    # runner 已 push 分支 → 系统确定性建 MR（git 门禁：feature → nightly，人审）
    gl = _gitlab(group)
    if not gl:
        dev.status = "failed"
        dev.error = "研发组 GitLab 配置缺失，无法建 MR（分支已推送）"
        return
    source = dev.branch or body.data.get("branch", "")
    target = mr_target_branch(req, project)
    try:
        async with client_ctx() as client:
            if not await gl.branch_exists(client, project.gitlab_project_id, target):
                dev.status = "failed"
                dev.error = f"MR 目标分支 {target} 不存在，无法创建 MR"
                await notify(
                    db,
                    group,
                    f"❌ 任务 {dev.code} 无法创建 MR：{dev.error}\n需求 {req.code}《{req.title}》",
                    reason="mr_failed",
                    mention=merge_mentions(creator, *owners),
                )
                return
            try:
                diff = await gl.compare_refs(client, project.gitlab_project_id, target, source)
            except Exception:  # noqa: BLE001 compare 失败按无可合入改动处理
                diff = None
            if not diff or not diff.get("commits") or not diff.get("diffs"):
                dev.status = "failed"
                dev.error = "MR 无可合入改动（0 提交或 0 文件差异）"
                await notify(
                    db,
                    group,
                    f"❌ 任务 {dev.code} 无法创建 MR：{dev.error}\n需求 {req.code}《{req.title}》",
                    reason="mr_failed",
                    mention=merge_mentions(creator, *owners),
                )
                return
            mr = await gl.create_mr(
                client,
                project.gitlab_project_id,
                source=source,
                target=target,
                title=f"{dev.code}：{req.title}",
                description=(
                    f"任务 {dev.code}（需求 {req.code}）由 AI 完成。\n\n"
                    f"## 执行计划\n{req.plan_md or '（无）'}\n\n"
                    "🤖 Generated with 经纬AI研发交付平台"
                ),
                assignee_usernames=reviewers,
            )
            # 新 MR 已创建成功 → 才关闭被它取代的同需求同仓旧 open MR
            await _close_superseded_mrs(
                db, gl, client, req, project, dev, mr.get("iid")
            )
    except Exception as e:  # noqa: BLE001
        # httpx 超时异常 str(e) 可能为空：补异常类名，既便于排查也让自动重试能识别瞬时故障
        mr_err = str(e) or e.__class__.__name__
        dev.status = "failed"
        dev.error = f"MR 创建失败：{mr_err}"
        await notify(
            db,
            group,
            f"❌ 任务 {dev.code} 的 MR 创建失败：{mr_err}",
            reason="mr_failed",
            mention=merge_mentions(creator, *owners),
        )
        return

    dev.mr_iid = mr["iid"]
    dev.mr_url = mr.get("web_url")
    dev.status = "mr_created"
    dev.retry_count = 0


def _review_issue_severity(issue: dict) -> str:
    sev = str(issue.get("severity") or "mid").strip().lower()
    return {
        "critical": "high",
        "p0": "high",
        "medium": "mid",
        "moderate": "mid",
        "info": "low",
        "minor": "low",
    }.get(sev, sev)


_REWORK_SKIP_NOTE = "仅存量/低优先问题，未触发方案返工"


def _rework_decision(review: MrReview, only_introduced: bool) -> tuple[bool, str]:
    """modify 是否触发方案返工；返回 (是否返工, 未触发时给评论/通知的说明)。"""
    if review.verdict != "modify":
        return False, ""
    if not only_introduced:
        return True, ""
    issues = [i for i in (review.issues or []) if isinstance(i, dict)]
    eligible = [
        i
        for i in issues
        if i.get("introduced_by_mr") is not False
        and _review_issue_severity(i) in ("high", "mid", "blocker")
    ]
    if eligible:
        return True, ""
    return False, _REWORK_SKIP_NOTE


def _brief_conclusion(summary: str, limit: int = 200) -> str:
    """从评审 summary（可能是完整报告）里抽一句话结论，避免把整篇报告塞进返工输入。"""
    text = (summary or "").strip()
    for pattern in (
        r"\*\*结论摘要\*\*：\s*(.+)",
        r"\*\*评审结论\*\*：[^\n]*?—\s*(.+)",
    ):
        m = re.search(pattern, text)
        if m:
            line = m.group(1).strip()
            if line:
                return line[:limit]
    for raw in text.splitlines():
        line = raw.strip().lstrip("#>*- ").strip()
        if line:
            return line[:limit]
    return ""


def _compact_rework_findings(review: MrReview) -> str:
    """返工输入只带结构化 issues（+一句话结论），限长 4000 字符。"""
    issues = [i for i in (review.issues or []) if isinstance(i, dict)]
    selected = [i for i in issues if i.get("introduced_by_mr") is not False]
    conclusion = _brief_conclusion(review.summary or "")
    lines = [f"MR !{review.mr_iid} 评审结论：{conclusion or review.verdict}"]
    for item in selected:
        sev = _review_issue_severity(item)
        loc = str(item.get("file") or "?")
        line = item.get("line")
        if line:
            loc += f":{line}"
        tag = "存量" if item.get("introduced_by_mr") is False else "本轮引入"
        note = " ".join(str(item.get("note") or item.get("description") or "").split())
        lines.append(f"- [{sev}] {loc} ({tag}) {note}")
    return "\n".join(lines).strip()[:4000]


def _legacy_rework_findings(review: MrReview) -> str:
    """开关关闭时的旧行为：summary 全文（截断 12000）+ 旧格式 issues。"""
    findings = (review.summary or "").strip()[:12000]
    issues = "\n".join(
        f"- {item.get('title') or item.get('file') or ''}：{item.get('description') or item.get('note') or ''}"
        for item in (review.issues or [])
    )
    return (findings + "\n" + issues).strip()


def _review_comment(review: MrReview, gate: str, rework_note: str = "") -> str:
    head = f"🤖 经纬AI研发交付平台 AI 初审 · `{review.head_sha[:8]}` · 结论："
    if review.verdict == "approve":
        ci = f"待 CI 转绿（{gate.removeprefix('ci:')}）后自动放行" if gate else "已通过或无 CI"
        return f"{head}✅ 可批准\n{review.summary or ''}\n（CI 门禁：{ci}）"
    if review.verdict == "modify":
        issues = "\n".join(
            f"- `{i.get('file', '?')}`:{i.get('line', '?')} [{i.get('severity', '?')}] {i.get('note', '')}"
            for i in (review.issues or [])
        )
        summary = review.summary or ""
        # 新版 summary 是完整 Markdown 报告且已列出 AI 问题，避免在评论末尾重复一遍
        tail = "" if "## 四、发现与建议" in summary else (f"\n{issues}" if issues else "")
        note = f"\n\n> {rework_note}" if rework_note else ""
        return f"{head}⚠️ 需修改\n{summary}{tail}{note}"
    return f"{head}❌ 初审失败\n{review.error or 'runner 执行失败'}"


_VERDICT_TEXT: dict[str, str] = {"approve": "✅ 可批准", "modify": "⚠️ 需修改", "failed": "❌ 初审失败"}


async def _notify_review_result(
    db: AsyncSession, group: DevGroup, project: System, review: MrReview, rework_note: str = ""
) -> None:
    """评审结论双通道之一：GitLab 评论之外，octo 同步 @审核人（=任务创建人=需求认领人）。

    approve 不单发：并入每天 09:00 的「待你处理」汇总，避免一条 MR 反复刷群。
    """
    if review.verdict == "approve":
        return
    row = (
        await db.execute(
            select(DevTask, Requirement, Person)
            .join(Requirement, DevTask.requirement_id == Requirement.id)
            .join(Person, DevTask.creator_id == Person.id)
            .where(
                func.coalesce(DevTask.system_id, Requirement.system_id) == project.id,
                DevTask.mr_iid == review.mr_iid,
            )
        )
    ).first()
    text = (
        f"📋 代码评审结论：{project.path} !{review.mr_iid} "
        f"{_VERDICT_TEXT.get(review.verdict, review.verdict)}"
    )
    detail = (review.summary or review.error or "").strip()
    if len(detail) > 1500:
        detail = detail[:1500] + "…"
    if detail:
        text += f"\n{detail}"
    if rework_note:
        text += f"\n{rework_note}"
    if row:
        text += f"\n任务 {row.DevTask.code} · 需求 {row.Requirement.code}《{row.Requirement.title}》{row.DevTask.mr_url or ''}"
    owners = await project_owners(db, project.id)
    await notify(
        db, group, text, reason="mr_reviewed", mention=merge_mentions(row.Person if row else None, *owners)
    )


async def _finish_mr_review(db: AsyncSession, task: RunnerTask, body: TaskResultIn) -> None:
    """runner 初审结论落 MrReview（幂等：占位行入队时已建）→ CI 门禁判定 → MR 审计评论。"""
    p = task.payload or {}
    mr = p.get("mr") or {}
    project = await db.get(System, p.get("system_id"))
    if not project or not mr.get("iid"):
        return
    group = await db.get(DevGroup, project.group_id)

    review = await db.scalar(
        select(MrReview).where(
            MrReview.system_id == project.id,
            MrReview.mr_iid == mr["iid"],
            MrReview.head_sha == mr.get("sha", ""),
        )
    )
    if not review:  # 占位行缺失（异常路径）补建，保证 (project,iid,sha) 必有留痕
        review = MrReview(
            system_id=project.id,
            group_id=group.id,
            mr_iid=mr["iid"],
            head_sha=mr.get("sha", ""),
            title=str(mr.get("title") or "")[:256],
            changed_files=p.get("changed_files") or [],
            verdict="pending",
        )
        db.add(review)
        await db.flush()

    data = body.data or {}
    if body.status == "done" and data.get("status") == "reviewed":
        review.verdict = data.get("verdict", "failed")
        review.error = None
        # summary 存完整 Markdown 评审报告（报告体约 6–12KB；Text 列无需迁移）
        review.summary = (data.get("summary") or "")[:60_000]
        review.issues = data.get("issues") or []
        review.changed_files = data.get("changed_files") or review.changed_files
    elif body.status == "done" and data.get("status") == "skipped":
        review.verdict, review.error = "failed", data.get("reason") or "跳过"
        return  # sha 已不可达，无可评论的 MR 内容
    else:
        review.verdict, review.error = "failed", body.error or "runner 执行失败"

    only_introduced = get_settings().rework_only_introduced
    should_rework, rework_note = _rework_decision(review, only_introduced)
    if review.verdict == "modify" and not should_rework:
        log.info(
            "mr_review !%s modify but skip rework (%s): only_introduced=%s issues=%d",
            review.mr_iid, rework_note, only_introduced, len(review.issues or []),
        )

    gl = _gitlab(group)
    if not gl:
        review.error = (review.error or "") + "；GitLab 配置缺失，审计评论未发"
        return
    try:
        async with client_ctx() as client:
            gate = ""
            pipes = await gl.mr_pipelines(client, project.gitlab_project_id, review.mr_iid)
            mine = [x for x in pipes if str(x.get("sha") or "").startswith(review.head_sha[:12])]
            if mine:
                latest = max(mine, key=lambda x: x.get("id") or 0)
                review.pipeline_url = latest.get("web_url")
                if latest.get("status") != "success":  # 宽松口径：非 success 一律视为未绿
                    gate = f"ci:{latest.get('status', 'unknown')}"
            review.gate = gate
            await gl.add_mr_note(
                client,
                project.gitlab_project_id,
                review.mr_iid,
                _review_comment(review, gate, rework_note),
            )
            review.commented = True
            await _notify_review_result(db, group, project, review, rework_note)
            if review.verdict == "approve":
                # 直通自动放行（全链硬门禁在 try_autoflow 里，不可放行不记死，sweep 兜底重试）
                await try_autoflow(db, group, project, review, gl, client)
    except Exception:  # noqa: BLE001 评论/gate 失败不吞初审结论
        log.warning("mr_review gate/comment failed for !%s", review.mr_iid, exc_info=True)

    # 判「需修改」且确有本轮引入的高/中优先级问题 → 启动方案返工
    if should_rework:
        req_id = task.requirement_id
        if not req_id:
            # 旧入队路径的 mr_review 任务没带 requirement_id：按 (系统, MR) 反查任务归属
            req_id = await db.scalar(
                select(DevTask.requirement_id)
                .join(Requirement, DevTask.requirement_id == Requirement.id)
                .where(
                    func.coalesce(DevTask.system_id, Requirement.system_id) == project.id,
                    DevTask.mr_iid == review.mr_iid,
                )
                .order_by(DevTask.id.desc())
                .limit(1)
            )
        if req_id and await ft.has_active_fine_tune(db, req_id):
            log.info("mr_review !%s skip rework: requirement %s has active fine-tune", review.mr_iid, req_id)
            should_rework = False
        if should_rework and req_id:
            findings = (
                _compact_rework_findings(review)
                if only_introduced
                else _legacy_rework_findings(review)
            )
            try:
                from ..rework import start_rework

                await start_rework(db, req_id, findings)
            except Exception:  # noqa: BLE001 返工投递失败不影响初审结果落库
                log.warning("start_rework failed for !%s", review.mr_iid, exc_info=True)
