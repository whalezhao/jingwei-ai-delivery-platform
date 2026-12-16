"""webhook 配置与投递记录。

Vega 适配：订阅方挂在 vega 系统（system_id）下 —— 系统是这套测试数据的边界。
一个系统可以配多个 webhook，各自选订阅哪些事件，形如 GitLab。
"""

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import delete, select

from ..deps import CurrentPerson, DbSession, require_system_access
from ..models import Webhook, WebhookDelivery
from ..schemas import (
    WebhookCreate,
    WebhookDeliveryOut,
    WebhookEventOut,
    WebhookOut,
    WebhookUpdate,
)
from ..webhook import EVENTS, deliver_now, join_ids, ping_payload, split_ids

router = APIRouter(tags=["webhooks"])

KINDS = {"generic", "wecom", "feishu", "dingtalk", "slack"}


def _out(hook: Webhook, last: WebhookDelivery | None = None) -> WebhookOut:
    return WebhookOut(
        id=hook.id,
        system_id=hook.system_id,
        name=hook.name,
        kind=hook.kind,
        url=hook.url,
        events=split_ids(hook.events),
        include_yaml=hook.include_yaml,
        is_active=hook.is_active,
        created_by=hook.created_by,
        created_at=hook.created_at,
        # 密钥只回「设没设」。注意它不像 API Key 那样只存哈希 ——
        # HMAC 验签必须拿到原文，所以它的保护级别等同于数据库本身。
        secret_set=bool(hook.secret),
        last_delivery_at=last.created_at if last else None,
        last_delivery_status=last.status if last else None,
    )


def _validate(url: str, events: list[str], kind: str, secret: str | None) -> None:
    if kind not in KINDS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "未知通知渠道类型")
    if not url.startswith(("http://", "https://")):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "地址必须以 http:// 或 https:// 开头")
    unknown = [e for e in events if e not in EVENTS]
    if unknown:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"未知事件：{'、'.join(unknown)}")
    if not events:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "至少要订阅一个事件")
    if kind == "generic" and not secret:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "通用 Webhook 必须设置签名密钥")


async def _require_hook(
    db, webhook_id: uuid.UUID, person: CurrentPerson, minimum: str = "edit"
) -> Webhook:
    hook = await db.get(Webhook, webhook_id)
    if hook is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "webhook 不存在")
    await require_system_access(db, hook.system_id, person, minimum)
    return hook


async def _last_deliveries(db, hook_ids: list[uuid.UUID]) -> dict[uuid.UUID, WebhookDelivery]:
    """每个 webhook 最近一次投递 —— 列表上要能一眼看出「通不通」。"""
    if not hook_ids:
        return {}
    rows = (
        await db.execute(
            select(WebhookDelivery)
            .where(WebhookDelivery.webhook_id.in_(hook_ids))
            .order_by(WebhookDelivery.webhook_id, WebhookDelivery.created_at.desc())
        )
    ).scalars()
    latest: dict[uuid.UUID, WebhookDelivery] = {}
    for row in rows:
        latest.setdefault(row.webhook_id, row)
    return latest


@router.get("/api/webhook-events", response_model=list[WebhookEventOut])
async def list_event_types(person: CurrentPerson) -> list[WebhookEventOut]:
    """可选事件清单，前端直接渲染成勾选项。"""
    return [WebhookEventOut(event=e, label=label) for e, label in EVENTS.items()]


@router.get("/api/systems/{system_id}/webhooks", response_model=list[WebhookOut])
async def list_webhooks(
    system_id: int, person: CurrentPerson, db: DbSession
) -> list[WebhookOut]:
    await require_system_access(db, system_id, person)
    hooks = list(
        (
            await db.execute(
                select(Webhook)
                .where(Webhook.system_id == system_id)
                .order_by(Webhook.created_at)
            )
        ).scalars()
    )
    last = await _last_deliveries(db, [hook.id for hook in hooks])
    return [_out(hook, last.get(hook.id)) for hook in hooks]


@router.post(
    "/api/systems/{system_id}/webhooks",
    response_model=WebhookOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_webhook(
    system_id: int, body: WebhookCreate, person: CurrentPerson, db: DbSession
) -> WebhookOut:
    await require_system_access(db, system_id, person, "edit")
    _validate(body.url, body.events, body.kind, body.secret)
    hook = Webhook(
        system_id=system_id,
        name=body.name,
        kind=body.kind,
        url=body.url,
        secret=body.secret,
        events=join_ids(body.events),
        include_yaml=body.include_yaml,
        is_active=body.is_active,
        created_by=person.id,
    )
    db.add(hook)
    await db.commit()
    await db.refresh(hook)
    return _out(hook)


@router.patch("/api/webhooks/{webhook_id}", response_model=WebhookOut)
async def update_webhook(
    webhook_id: uuid.UUID, body: WebhookUpdate, person: CurrentPerson, db: DbSession
) -> WebhookOut:
    hook = await _require_hook(db, webhook_id, person)
    data = body.model_dump(exclude_unset=True)
    url = data.get("url", hook.url)
    kind = data.get("kind", hook.kind)
    # 传了 secret 就是换密钥；传空串当「保留原样」，避免前端把掩码回传
    secret = data.get("secret") or hook.secret
    events = data.get("events")
    _validate(url, events if events is not None else split_ids(hook.events), kind, secret)
    for field, value in data.items():
        if field == "events" and value is not None:
            hook.events = join_ids(value)
        elif field == "secret":
            if value:
                hook.secret = value
        else:
            setattr(hook, field, value)
    await db.commit()
    await db.refresh(hook)
    last = await _last_deliveries(db, [hook.id])
    return _out(hook, last.get(hook.id))


@router.delete("/api/webhooks/{webhook_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_webhook(
    webhook_id: uuid.UUID, person: CurrentPerson, db: DbSession
) -> None:
    hook = await _require_hook(db, webhook_id, person)
    await db.execute(delete(WebhookDelivery).where(WebhookDelivery.webhook_id == hook.id))
    await db.delete(hook)
    await db.commit()


@router.post("/api/webhooks/{webhook_id}/test", response_model=WebhookDeliveryOut)
async def test_webhook(
    webhook_id: uuid.UUID, person: CurrentPerson, db: DbSession
) -> WebhookDelivery:
    """发一条 ping 到配置的地址，返回投递结果 —— 配好之后点一下就知道通不通。"""
    hook = await _require_hook(db, webhook_id, person)
    return await deliver_now(db, hook, ping_payload(hook.system_id))


@router.get(
    "/api/webhooks/{webhook_id}/deliveries", response_model=list[WebhookDeliveryOut]
)
async def list_deliveries(
    webhook_id: uuid.UUID,
    person: CurrentPerson,
    db: DbSession,
    limit: int = Query(default=50, ge=1, le=200),
) -> list[WebhookDelivery]:
    hook = await _require_hook(db, webhook_id, person)
    return list(
        (
            await db.execute(
                select(WebhookDelivery)
                .where(WebhookDelivery.webhook_id == hook.id)
                .order_by(WebhookDelivery.created_at.desc())
                .limit(limit)
            )
        ).scalars()
    )


@router.post("/api/webhooks/{webhook_id}/deliveries/{delivery_id}/redeliver")
async def redeliver(
    webhook_id: uuid.UUID, delivery_id: uuid.UUID, person: CurrentPerson, db: DbSession
) -> dict[str, str]:
    hook = await _require_hook(db, webhook_id, person)
    row = await db.get(WebhookDelivery, delivery_id)
    if row is None or row.webhook_id != hook.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "投递记录不存在")
    row.status = "pending"
    row.attempts = 0
    row.next_attempt_at = datetime.now(UTC)
    row.response_status = None
    row.response_snippet = None
    row.error = None
    row.finished_at = None
    await db.commit()
    return {"status": "queued"}