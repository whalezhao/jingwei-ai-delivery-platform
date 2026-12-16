"""Webhook 事件投递。

Vega 适配：订阅方按 vega 系统（qa_webhooks.system_id）归属，没有团队维度；
邮件/群通知仍走 vega 自己的 notify/octo，这里只做对外 HTTP 回调。

投递是「先入队、后发送」：业务代码只调 enqueue()，deliver_loop 在后台按
next_attempt_at 重试，失败按 1m→2m→4m→8m→16m→30m 退避后放弃。
"""

import asyncio
import hashlib
import hmac
import json
import logging
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .db import SessionLocal
from .models import (
    Feature,
    Run,
    RunBatch,
    TaskCase,
    TestCase,
    TestTask,
    Webhook,
    WebhookDelivery,
)

log = logging.getLogger("webhook")

EVENTS: dict[str, str] = {
    "task.signed": "任务签名（人工审核通过）",
    "batch.completed": "一次执行完成",
    "batch.assessed": "AI 评估完成（给出结果结论与建议）",
    "quality_gate.failed": "质量门禁未通过",
    "schedule.failed": "定时执行失败",
    "model.unhealthy": "系统模型不可用",
    "ping": "测试投递（配好之后点一下看通不通）",
}

POLL_SECONDS = 5
MAX_ATTEMPTS = 6
REQUEST_TIMEOUT = 10.0
_SNIPPET = 500


def split_ids(raw: str | None) -> list[str]:
    return [part.strip() for part in (raw or "").split(",") if part.strip()]


def join_ids(events: list[str]) -> str:
    return ",".join(dict.fromkeys(e.strip() for e in events if e.strip()))


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z") if value else None


async def case_set_hash(db: AsyncSession, task_id: uuid.UUID) -> tuple[str, int]:
    """任务用例集的内容指纹 + 条数。

    按用例 id 排序后逐条喂 sha256，所以同一份集合每次算出来都一样；改了任何一条
    用例的名称或 YAML，指纹就变。
    """
    rows = (
        await db.execute(
            select(TestCase.id, TestCase.name, TestCase.yaml_content, Feature.name)
            .join(TaskCase, TaskCase.case_id == TestCase.id)
            .join(Feature, Feature.id == TestCase.feature_id)
            .where(TaskCase.task_id == task_id)
        )
    ).all()
    digest = hashlib.sha256()
    for cid, name, yaml, feature_name in sorted(rows, key=lambda r: str(r[0])):
        digest.update(f"{cid}\x00{name}\x00{feature_name}\x00{yaml}\x00".encode())
    return digest.hexdigest(), len(rows)


async def enqueue(
    db: AsyncSession,
    *,
    system_id: int,
    event: str,
    ref_id: uuid.UUID | None = None,
    payload: dict[str, Any] | None = None,
) -> int:
    """把事件写入投递队列，返回入队条数。只入队，不在这里等发送。"""
    hooks = list(
        (
            await db.execute(
                select(Webhook).where(
                    Webhook.system_id == system_id, Webhook.is_active.is_(True)
                )
            )
        ).scalars()
    )
    count = 0
    body = {
        "event": event,
        "occurred_at": _iso(datetime.now(UTC)),
        "system_id": system_id,
        "ref_id": str(ref_id) if ref_id else None,
        **(payload or {}),
    }
    for hook in hooks:
        events = split_ids(hook.events)
        if "all" not in events and event not in events:
            continue
        db.add(
            WebhookDelivery(
                webhook_id=hook.id,
                event=event,
                payload=body,
                status="pending",
                attempts=0,
                next_attempt_at=datetime.now(UTC),
            )
        )
        count += 1
    return count


def sign(secret: str, timestamp: str, body: bytes) -> str:
    mac = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256)
    return f"sha256={mac.hexdigest()}"


async def _send(hook: Webhook, payload: dict) -> tuple[bool, int | None, str | None, str | None]:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    timestamp = str(int(time.time()))
    headers = {
        "Content-Type": "application/json",
        "X-QA-Event": str(payload.get("event") or ""),
        "X-QA-Timestamp": timestamp,
    }
    if hook.secret:
        headers["X-QA-Signature"] = sign(hook.secret, timestamp, body)
    try:
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT, trust_env=False) as client:
            resp = await client.post(hook.url, content=body, headers=headers)
    except Exception as exc:  # noqa: BLE001 - 网络异常种类太多，统一记错误
        return False, None, None, f"{type(exc).__name__}: {exc}"[:500]
    ok = 200 <= resp.status_code < 300
    snippet = resp.text[:_SNIPPET] if resp.text else None
    return ok, resp.status_code, snippet, None if ok else f"HTTP {resp.status_code}"


def _retry_delay(attempts: int) -> timedelta:
    return timedelta(minutes=min(30, 2 ** max(0, attempts - 1)))


async def _deliver_due(db: AsyncSession, limit: int = 20) -> int:
    now = datetime.now(UTC)
    rows = list(
        (
            await db.execute(
                select(WebhookDelivery)
                .where(
                    WebhookDelivery.status == "pending",
                    WebhookDelivery.next_attempt_at <= now,
                )
                .order_by(WebhookDelivery.next_attempt_at)
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
        ).scalars()
    )
    if not rows:
        return 0
    sent = 0
    for row in rows:
        hook = await db.get(Webhook, row.webhook_id)
        if hook is None or not hook.is_active:
            row.status = "abandoned"
            row.error = "webhook 已删除或停用"
            row.finished_at = now
            continue
        ok, status_code, snippet, error = await _send(hook, row.payload or {})
        row.attempts = (row.attempts or 0) + 1
        row.response_status = status_code
        row.response_snippet = snippet
        row.error = error
        if ok:
            row.status = "succeeded"
            row.finished_at = now
            sent += 1
        elif row.attempts >= MAX_ATTEMPTS:
            row.status = "failed"
            row.finished_at = now
        else:
            row.next_attempt_at = now + _retry_delay(row.attempts)
    await db.commit()
    return sent


async def deliver_loop() -> None:
    while True:
        try:
            async with SessionLocal() as db:
                await _deliver_due(db)
        except Exception:  # 后台协程不能因单次失败退出
            log.exception("webhook 投递循环异常")
        await asyncio.sleep(POLL_SECONDS)


def ping_payload(system_id: int) -> dict[str, Any]:
    return {
        "event": "ping",
        "occurred_at": _iso(datetime.now(UTC)),
        "system_id": system_id,
        "ref_id": None,
        "message": "这是一条测试投递，收到即说明地址与签名校验通过",
    }


async def deliver_now(db: AsyncSession, hook: Webhook, payload: dict[str, Any]) -> WebhookDelivery:
    """立即发一条并落投递记录 —— 配置页的「测试」按钮用。"""
    now = datetime.now(UTC)
    row = WebhookDelivery(
        webhook_id=hook.id,
        event=str(payload.get("event") or "ping"),
        payload=payload,
        status="pending",
        attempts=1,
        next_attempt_at=now,
    )
    db.add(row)
    ok, status_code, snippet, error = await _send(hook, payload)
    row.response_status = status_code
    row.response_snippet = snippet
    row.error = error
    row.status = "succeeded" if ok else "failed"
    row.finished_at = now
    await db.commit()
    await db.refresh(row)
    return row


async def batch_payload(db: AsyncSession, batch: RunBatch) -> dict[str, Any]:
    """批次完成事件的载荷：任务名 + 环境 + 通过/失败统计。"""
    task = await db.get(TestTask, batch.task_id) if batch.task_id else None
    runs = (
        await db.execute(
            select(Run.passed, Run.failed, Run.not_run).where(Run.batch_id == batch.id)
        )
    ).all()
    return {
        "batch_id": str(batch.id),
        "task_id": str(batch.task_id) if batch.task_id else None,
        "task_name": task.name if task is not None else batch.name,
        "environment_name": batch.environment_name,
        "total": sum(int(r.passed or 0) + int(r.failed or 0) + int(r.not_run or 0) for r in runs),
        "passed": sum(int(r.passed or 0) for r in runs),
        "failed": sum(int(r.failed or 0) for r in runs),
    }