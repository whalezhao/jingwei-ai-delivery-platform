from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy import case, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..auth import current_person
from ..bus import bus
from ..config import get_settings
from ..crypto import decrypt
from ..db import get_db, sessionmaker
from ..gitlab import GitlabClient, client_ctx
from ..llm import am_user_key, build_claude_env, resolve_llm
from ..models import (
    DevGroup,
    DevTask,
    DevTaskEvent,
    GroupMember,
    Person,
    PlanAttachment,
    PlanEvent,
    PlanMessage,
    PlanReview,
    PlanVersion,
    MrReview,
    System,
    Requirement,
    RequirementDoc,
    RequirementSystem,
    RunnerNode,
    RunnerTask,
    utcnow,
)
from ..jobs import MR_CLOSED_MARK
from ..numbering import gen_session_id, next_requirement_code, next_task_code
from ..notify import merge_mentions, notify, project_owners
from ..queue import enqueue
from ..bug_feedback import (
    previous_mr_baseline,
    snapshot_iteration_branches,
    task_base_branch,
)
from ..plan_scope import NO_CHANGE, UNKNOWN, parse_plan_scope, parse_rework_scope
from ..schemas import (
    BugFeedbackIn,
    DevTaskOut,
    PlanClearIn,
    PlanMessageIn,
    PlanReviewEventsOut,
    PlanReviewIn,
    PlanReviewOut,
    PlanVersionIn,
    RequirementDocIn,
    RequirementIn,
    RequirementOut,
    RequirementTagsIn,
    RequirementTaskIn,
    RequirementUpdate,
)
from . import person_to_out
from .am import am_names
from .nodes import HEARTBEAT_OFFLINE_S

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/requirements", tags=["requirements"])


def _split_tags(raw: str | None) -> list[str]:
    return [t for t in (raw or "").split(",") if t]


def _join_tags(tags: list[str]) -> str | None:
    """去空白、去重、单个 ≤32 字符、最多 10 个。逗号是存储分隔符，含逗号的标签会被拆开。"""
    clean: list[str] = []
    for t in tags:
        t = " ".join(str(t).split())[:32]
        if t and t not in clean:
            clean.append(t)
    return ",".join(clean[:10]) or None


def _system_out(r: Requirement, s: System) -> dict:
    return {
        "id": s.id,
        "name": s.name,
        "path": s.path,
        "role": "primary" if s.id == r.system_id else "related",
    }


_PLAN_BLOCK = re.compile(
    r"<!--\s*vega:plan:begin\s*-->(.*?)<!--\s*vega:plan:end\s*-->", re.DOTALL
)


def _plan_from_message(text: str | None) -> str:
    """assistant 消息里的方案块正文（与 rework 的标记约定一致）。"""
    match = _PLAN_BLOCK.search(text or "")
    return match.group(1).strip() if match else ""


async def _plan_fallbacks(db: AsyncSession, reqs: list[Requirement]) -> dict[int, str]:
    """定稿前的方案正文：最新 PlanVersion → 最近一条 assistant 方案消息里的方案块。

    plan_md 只有 finalize 才写，但方案对话早就产出了正文；不兜底的话前端在定稿前
    永远拿不到「某仓未覆盖」提示。列表接口一次批量取回，避免 N+1。
    """
    ids = [r.id for r in reqs if not (r.plan_md or "").strip()]
    if not ids:
        return {}
    latest_version = (
        select(PlanVersion.requirement_id, func.max(PlanVersion.id).label("id"))
        .where(PlanVersion.requirement_id.in_(ids))
        .group_by(PlanVersion.requirement_id)
        .subquery()
    )
    texts = {
        v.requirement_id: v.content or ""
        for v in (
            await db.scalars(
                select(PlanVersion).join(latest_version, PlanVersion.id == latest_version.c.id)
            )
        ).all()
    }
    missing = [i for i in ids if not (texts.get(i) or "").strip()]
    if missing:
        latest_message = (
            select(PlanMessage.requirement_id, func.max(PlanMessage.id).label("id"))
            .where(
                PlanMessage.requirement_id.in_(missing),
                PlanMessage.role == "assistant",
                PlanMessage.mode == "plan",
            )
            .group_by(PlanMessage.requirement_id)
            .subquery()
        )
        for msg in (
            await db.scalars(
                select(PlanMessage).join(latest_message, PlanMessage.id == latest_message.c.id)
            )
        ).all():
            text = _plan_from_message(msg.content)
            if text:
                texts[msg.requirement_id] = text
    return {i: t for i, t in texts.items() if (t or "").strip()}


async def _plan_fallback(db: AsyncSession, req: Requirement) -> str | None:
    return (await _plan_fallbacks(db, [req])).get(req.id)


def _plan_coverage(
    r: Requirement, systems: list[System], plan_text: str | None = None
) -> list[dict]:
    """方案对每个仓的覆盖与是否需迭代：解析「## 改动点（按仓库）」里的仓小节。

    plan_md 为空时用定稿前的方案正文（plan_text）兜底。
    covered：方案是否给了该仓小节（没有该节时退回全文找路径/名称，兼容旧方案）；
    needs_iteration：定稿是否为该仓建开发任务（明确无改动为 false，其余沿用旧行为 true）。
    """
    plan = (r.plan_md or "").strip() or (plan_text or "").strip()
    if not plan or not systems:
        return []
    scope = parse_plan_scope(plan, systems)
    low = plan.lower()
    out = []
    for s in systems:
        tokens = [t for t in ((s.path or "").lower(), (s.name or "").lower()) if t]
        covered = s.id in scope.covered or (
            not scope.has_section and any(t in low for t in tokens)
        )
        out.append(
            {
                "system_id": s.id,
                "path": s.path,
                "role": "primary" if s.id == r.system_id else "related",
                "covered": covered,
                "needs_iteration": scope.statuses.get(s.id, UNKNOWN) != NO_CHANGE,
            }
        )
    return out


async def _linked_systems(db: AsyncSession, req: Requirement) -> list[System]:
    """需求的全部仓库，主仓在首位。

    没有关联行时（迁移前/测试直接建的数据）回落到 requirement.system_id，
    保证存量单仓需求在任何读路径上行为不变。
    """
    rows = (
        await db.scalars(
            select(System)
            .join(RequirementSystem, RequirementSystem.system_id == System.id)
            .where(RequirementSystem.requirement_id == req.id)
            .order_by(
                case((RequirementSystem.role == "primary", 0), else_=1),
                RequirementSystem.id,
            )
        )
    ).all()
    if rows:
        return list(rows)
    primary = await db.get(System, req.system_id)
    return [primary] if primary else []


async def _systems_by_req(db: AsyncSession, reqs: list[Requirement]) -> dict[int, list[System]]:
    """列表用：一次取全部需求的关联仓，避免逐行查。"""
    if not reqs:
        return {}
    rows = (
        await db.execute(
            select(RequirementSystem.requirement_id, System)
            .join(System, RequirementSystem.system_id == System.id)
            .where(RequirementSystem.requirement_id.in_([r.id for r in reqs]))
            .order_by(
                case((RequirementSystem.role == "primary", 0), else_=1),
                RequirementSystem.id,
            )
        )
    ).all()
    out: dict[int, list[System]] = {}
    for req_id, system in rows:
        out.setdefault(req_id, []).append(system)
    return out


async def _resolve_systems(
    db: AsyncSession, primary_id: int, related_ids: list[int]
) -> tuple[System, list[System]]:
    """校验主仓 + 关联仓：同研发组、AM 团队一致，否则 400。

    同组是硬约束：GitLab token、octo 群、成员身份都挂在组上；AM 团队不一致会让
    一个方案会话里混入两套团队资产，模型上下文直接失真。
    """
    ids = list(dict.fromkeys([primary_id, *related_ids]))
    systems = {
        s.id: s for s in (await db.scalars(select(System).where(System.id.in_(ids)))).all()
    }
    missing = [i for i in ids if i not in systems]
    if missing:
        raise HTTPException(404, f"系统不存在：{missing}")
    primary = systems[primary_id]
    group = await db.get(DevGroup, primary.group_id)
    team = primary.am_team_id or (group.am_team_id if group else None)
    related: list[System] = []
    for sid in ids:
        if sid == primary_id:
            continue
        s = systems[sid]
        if s.group_id != primary.group_id:
            raise HTTPException(400, f"关联系统 {s.path} 与主系统不在同一研发组")
        if (s.am_team_id or (group.am_team_id if group else None)) != team:
            raise HTTPException(400, f"关联系统 {s.path} 的 AM 团队与主系统不一致")
        related.append(s)
    return primary, related


async def _save_systems(
    db: AsyncSession, req_id: int, primary: System, related: list[System]
) -> None:
    await db.execute(delete(RequirementSystem).where(RequirementSystem.requirement_id == req_id))
    db.add(RequirementSystem(requirement_id=req_id, system_id=primary.id, role="primary"))
    for s in related:
        db.add(RequirementSystem(requirement_id=req_id, system_id=s.id, role="related"))


def req_to_out(
    r: Requirement,
    claimant: Person | None = None,
    project: System | None = None,
    proposer: Person | None = None,
    systems: list[System] | None = None,
    plan_text: str | None = None,
) -> dict:
    linked = systems if systems is not None else ([project] if project else [])
    return {
        "id": r.id,
        "system_id": r.system_id,
        "system_name": project.name if project else None,
        "systems": [_system_out(r, s) for s in linked],
        "system_ids": [s.id for s in linked if s.id != r.system_id],
        "plan_coverage": _plan_coverage(r, linked, plan_text),
        "code": r.code,
        "title": r.title,
        "description": r.description,
        "req_type": r.req_type,
        "status": r.status,
        # 迭代中 → 已上线自动转正式；不落库，避免与 status 不一致
        "iteration_status": "formal" if r.status == "online" else "iterating",
        "tags": _split_tags(r.tags),
        "claimant_id": r.claimant_id,
        "claimant_name": claimant.name if claimant else None,
        "proposer_id": r.proposer_id,
        "proposer_name": proposer.name if proposer else None,
        "plan_md": r.plan_md,
        "created_at": str(r.created_at) if r.created_at else None,
        "parent_requirement_id": r.parent_requirement_id,
        "bug_round": r.bug_round or 0,
        "iteration_branches": r.iteration_branches or {},
    }


async def _get_req(db: AsyncSession, req_id: int) -> Requirement:
    req = await db.get(Requirement, req_id)
    if not req:
        raise HTTPException(404, "需求不存在")
    return req


def _can_claim(req: Requirement, me: Person, has_final_doc: bool) -> bool:
    """当前登录人此刻能不能认领：池中 + 该阶段对应的角色（管理员不设限）。"""
    if req.status != "pool":
        return False
    if me.is_admin:
        return True
    # Bug 没有需求文档阶段，认领就要开发；普通需求按文档是否定稿分两段
    need = "dev" if (req.req_type == "bug" or has_final_doc) else "product"
    return need in (me.roles or [])


def _can_open(req: Requirement, me: Person) -> bool:
    """详情可见性：认领后也对全员只读开放；写操作各自做 claimant/admin 校验。"""
    return True


async def _get_req_open(db: AsyncSession, req_id: int, me: Person) -> Requirement:
    # 保留旧调用点：只读端点放开后这里只做存在性检查
    return await _get_req(db, req_id)


@router.get("", response_model=list[RequirementOut])
async def list_requirements(
    system_id: int | None = None,
    group_id: int | None = None,
    project_id: int | None = None,
    status: str | None = None,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> list[RequirementOut]:
    q = select(Requirement).order_by(Requirement.id.desc())
    if system_id:
        # 命中主仓或任一关联仓：在 B 仓视角也要看到主仓在 A 的跨仓需求
        q = q.where(
            or_(
                Requirement.system_id == system_id,
                Requirement.id.in_(
                    select(RequirementSystem.requirement_id).where(
                        RequirementSystem.system_id == system_id
                    )
                ),
            )
        )
    if group_id:
        q = q.join(System, Requirement.system_id == System.id).where(System.group_id == group_id)
    if project_id:
        q = q.where(
            Requirement.system_id.in_(
                select(System.id)
                .join(DevGroup, DevGroup.id == System.group_id)
                .where(DevGroup.project_id == project_id)
            )
        )
    if status:
        q = q.where(Requirement.status == status)
    rows = (await db.scalars(q)).all()
    projects = {
        p.id: p
        for p in (
            await db.scalars(select(System).where(System.id.in_([r.system_id for r in rows])))
        ).all()
    }
    linked = await _systems_by_req(db, rows)
    plan_texts = await _plan_fallbacks(db, rows)
    # 一次取全量定稿文档的需求 id，避免 N 次查
    finalized = set(
        await db.scalars(
            select(RequirementDoc.requirement_id).where(RequirementDoc.is_final.is_(True))
        )
    )
    # 认领人/提出人一次批量取，避免每行 2 次 db.get
    person_ids_needed = {x for r in rows for x in (r.claimant_id, r.proposer_id) if x}
    people = (
        {
            p.id: p
            for p in (await db.scalars(select(Person).where(Person.id.in_(person_ids_needed)))).all()
        }
        if person_ids_needed
        else {}
    )
    out = []
    for r in rows:
        claimant = people.get(r.claimant_id) if r.claimant_id else None
        proposer = people.get(r.proposer_id) if r.proposer_id else None
        systems = linked.get(r.id) or [p for p in (projects.get(r.system_id),) if p]
        # 列表照旧全量可见（只读摘要）；can_open / can_claim 告诉前端能不能点进详情、能不能认领
        out.append(
            {
                **req_to_out(
                    r, claimant, projects.get(r.system_id), proposer, systems, plan_texts.get(r.id)
                ),
                "can_open": _can_open(r, me),
                "can_claim": _can_claim(r, me, r.id in finalized),
            }
        )
    return out


@router.get("/{req_id}", response_model=RequirementOut)
async def get_requirement(
    req_id: int, db: AsyncSession = Depends(get_db), me: Person = Depends(current_person)
) -> RequirementOut:
    req = await _get_req_open(db, req_id, me)
    claimant = await db.get(Person, req.claimant_id) if req.claimant_id else None
    proposer = await db.get(Person, req.proposer_id) if req.proposer_id else None
    project = await db.get(System, req.system_id)
    systems = await _linked_systems(db, req)
    return {
        **req_to_out(req, claimant, project, proposer, systems, await _plan_fallback(db, req)),
        "can_open": True,
        "can_claim": _can_claim(req, me, await _has_final_doc(db, req.id)),
    }


@router.post("", response_model=RequirementOut)
async def create_requirement(
    body: RequirementIn, db: AsyncSession = Depends(get_db), me: Person = Depends(current_person)
) -> RequirementOut:
    project, related = await _resolve_systems(db, body.system_id, body.system_ids)
    code = await next_requirement_code(db, project.code_prefix)
    req = Requirement(
        system_id=project.id,
        code=code,
        title=body.title,
        description=body.description,
        req_type=body.req_type,
    )
    db.add(req)
    await db.flush()
    await _save_systems(db, req.id, project, related)
    await db.commit()
    await db.refresh(req)
    # 新建的需求必在池中、必无定稿文档：能不能认领只看角色
    return {
        **req_to_out(req, systems=[project, *related]),
        "can_claim": _can_claim(req, me, False),
    }


@router.put("/{req_id}", response_model=RequirementOut)
async def update_requirement(
    req_id: int,
    body: RequirementUpdate,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> RequirementOut:
    req = await _get_req(db, req_id)
    if req.status in ("confirmed", "archived", "online"):
        raise HTTPException(400, "需求已定稿，进入开发阶段，不能再修改")
    # 文档已定稿、等开发承接（claimant 已空出）时同样不许改：需求内容已定
    if req.claimant_id != me.id and (req.claimant_id is not None or req.proposer_id is not None) and not me.is_admin:
        raise HTTPException(403, "只有认领人或管理员可修改需求")

    data = body.model_dump(exclude_unset=True)
    if "title" in data:
        title = (data.pop("title") or "").strip()
        if not title:
            raise HTTPException(400, "标题不能为空")
        req.title = title
    if "description" in data:
        req.description = (data.pop("description") or "").strip() or None
    if data.get("system_ids") is not None:
        project, related = await _resolve_systems(db, req.system_id, data["system_ids"])
        await _save_systems(db, req.id, project, related)

    await db.commit()
    await db.refresh(req)
    claimant = await db.get(Person, req.claimant_id) if req.claimant_id else None
    project = await db.get(System, req.system_id)
    return req_to_out(
        req,
        claimant,
        project,
        systems=await _linked_systems(db, req),
        plan_text=await _plan_fallback(db, req),
    )


@router.put("/{req_id}/tags", response_model=RequirementOut)
async def update_requirement_tags(
    req_id: int,
    body: RequirementTagsIn,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> RequirementOut:
    """迭代版本标签：已定稿/已上线的需求也能改（发布后仍要按版本归档）。"""
    req = await _get_req(db, req_id)
    if req.claimant_id != me.id and (req.claimant_id is not None or req.proposer_id is not None) and not me.is_admin:
        raise HTTPException(403, "只有认领人或管理员可修改标签")
    req.tags = _join_tags(body.tags)
    await db.commit()
    await db.refresh(req)
    claimant = await db.get(Person, req.claimant_id) if req.claimant_id else None
    project = await db.get(System, req.system_id)
    return req_to_out(
        req,
        claimant,
        project,
        systems=await _linked_systems(db, req),
        plan_text=await _plan_fallback(db, req),
    )


@router.delete("/{req_id}")
async def delete_requirement(
    req_id: int, db: AsyncSession = Depends(get_db), me: Person = Depends(current_person)
) -> dict:
    """删除需求及其全部过程数据（文档、方案、会话、事件、任务）。

    任务必须全部处于终态且 MR 已收尾（closed/merged），否则 webhook 按
    (project, mr_iid) 找不到 DevTask 会静默 return，还开着的 MR 永远毕不了业。
    """
    req = await _get_req(db, req_id)
    if req.claimant_id != me.id and (req.claimant_id is not None or req.proposer_id is not None) and not me.is_admin:
        raise HTTPException(403, "只有认领人或管理员可删除需求")

    tasks = (await db.scalars(select(DevTask).where(DevTask.requirement_id == req.id))).all()

    def _finished(t: DevTask) -> bool:
        if t.mr_iid:
            # MR 已关闭，或已合入（webhook / merge_poll 收尾置 done 且不写关闭标记）
            return (t.error or "").startswith(MR_CLOSED_MARK) or t.status == "done"
        # 还没进开发流程（pending/failed）或没有 MR 的终态（done no_change / cancelled）
        return t.status in ("pending", "failed", "done", "cancelled")

    if any(not _finished(t) for t in tasks):
        raise HTTPException(400, "需求下已有任务进入开发/评审流程，不能删除")

    task_ids = [t.id for t in tasks]
    active_cond = RunnerTask.requirement_id == req.id
    if task_ids:
        active_cond = or_(active_cond, RunnerTask.dev_task_id.in_(task_ids))
    running = await db.scalar(
        select(RunnerTask.id)
        .where(active_cond, RunnerTask.status.in_(("queued", "claimed", "running")))
        .limit(1)
    )
    if running:
        raise HTTPException(400, "本轮还在生成，请先停止再删除")

    # 子表没有 ondelete cascade，且 dev_task.requirement_id 是 NOT NULL，逐个显式删更可控
    msg_ids = list(await db.scalars(select(PlanMessage.id).where(PlanMessage.requirement_id == req.id)))
    # plan_review 挂 requirement / plan_version / runner_task 三个外键，必须先删
    await db.execute(delete(PlanReview).where(PlanReview.requirement_id == req.id))
    if task_ids:
        await db.execute(delete(DevTaskEvent).where(DevTaskEvent.dev_task_id.in_(task_ids)))
    # plan_event 同时挂 requirement 和 runner_task：按任一维度删都会漏，先按需求删干净
    await db.execute(delete(PlanEvent).where(PlanEvent.requirement_id == req.id))
    await db.execute(delete(PlanAttachment).where(PlanAttachment.requirement_id == req.id))
    if msg_ids:
        await db.execute(delete(PlanMessage).where(PlanMessage.id.in_(msg_ids)))
    await db.execute(delete(PlanVersion).where(PlanVersion.requirement_id == req.id))
    await db.execute(delete(RequirementDoc).where(RequirementDoc.requirement_id == req.id))
    await db.execute(delete(RequirementSystem).where(RequirementSystem.requirement_id == req.id))
    rt_cond = RunnerTask.requirement_id == req.id
    if task_ids:
        rt_cond = or_(rt_cond, RunnerTask.dev_task_id.in_(task_ids))
    await db.execute(delete(RunnerTask).where(rt_cond))
    if task_ids:
        await db.execute(delete(DevTask).where(DevTask.id.in_(task_ids)))
    # mr_review 无 requirement 外键，按任务关联的 (system, mr_iid) 清理，避免留孤儿
    for system_id, mr_iid in {(t.system_id or req.system_id, t.mr_iid) for t in tasks if t.mr_iid}:
        await db.execute(
            delete(MrReview).where(MrReview.system_id == system_id, MrReview.mr_iid == mr_iid)
        )
    await db.delete(req)
    await db.commit()
    return {"ok": True, "code": req.code}


@router.post("/{req_id}/docs")
async def upload_doc(
    req_id: int,
    file: UploadFile,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    req = await _get_req(db, req_id)
    _reject_bug_doc(req)
    # 池中没人认领过的需求允许直接上传（录需求的一种方式）；已被认领或已由产品定稿
    # 移交出去之后，只能认领人自己传——否则别人可以往别人手里的需求塞文档
    if req.claimant_id != me.id and (req.claimant_id is not None or req.proposer_id is not None) and not me.is_admin:
        raise HTTPException(403, "只有认领人可上传需求文档")
    name = (file.filename or "doc").replace("\\", "/").rsplit("/", 1)[-1]
    if not name.endswith((".md", ".txt", ".markdown", ".docx")):
        raise HTTPException(400, "仅支持 .md / .txt / .docx")
    raw = await file.read()
    if not raw:
        raise HTTPException(400, "空文件")
    nxt = (await db.scalar(select(func.max(RequirementDoc.version)).where(RequirementDoc.requirement_id == req.id)) or 0) + 1
    first = nxt == 1
    db.add(
        RequirementDoc(
            requirement_id=req.id, filename=name, content=raw, version=nxt, is_final=first
        )
    )
    # 第一版即定稿（上传原型就是定稿需求）：同样要把认领权交给开发，
    # 否则会出现「有定稿文档但认领人仍是产品」的中间态，谁都走不下去
    if first:
        await _hand_over_to_dev(db, req)
    await db.commit()
    return {"ok": True, "filename": name, "size": len(raw), "version": nxt, "is_final": first}


@router.post("/{req_id}/docs/{doc_id}/finalize")
async def finalize_doc(
    req_id: int,
    doc_id: int,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    """把某个版本定为需求定稿版本（同需求唯一，其余自动取消）。

    定稿 = 产品这一段交卷：认领权交还需求池，等开发重新认领做方案。产品留痕为
    「需求提出人」，此后不再能打开详情。身兼开发的定稿人不必来回交接，认领权留在自己手上。
    """
    req = await _get_req(db, req_id)
    _reject_bug_doc(req)
    if req.claimant_id != me.id and not me.is_admin:
        raise HTTPException(403, "只有认领人可定稿文档")
    if req.status in ("confirmed", "archived", "online"):
        raise HTTPException(400, "需求已定稿")
    doc = await db.get(RequirementDoc, doc_id)
    if not doc or doc.requirement_id != req_id:
        raise HTTPException(404, "文档不存在")
    rows = (await db.scalars(select(RequirementDoc).where(RequirementDoc.requirement_id == req_id))).all()
    for d in rows:
        d.is_final = d.id == doc_id
    await _hand_over_to_dev(db, req)
    await db.commit()
    return {"ok": True, "final_version": doc.version}


async def _hand_over_to_dev(db: AsyncSession, req: Requirement) -> None:
    """需求文档定稿后把认领权交还需求池（只有开发能再认领）。"""
    claimant = await db.get(Person, req.claimant_id) if req.claimant_id else None
    if not claimant or claimant.is_admin or "dev" in (claimant.roles or []):
        return
    req.proposer_id = req.proposer_id or claimant.id
    req.claimant_id = None
    req.status = "pool"


@router.post("/{req_id}/docs/{doc_id}/unfinalize")
async def unfinalize_doc(
    req_id: int,
    doc_id: int,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    """撤回需求文档定稿：仅在方案未定稿（pool / claimed）时可回退，回到需求讨论。

    定稿后认领权已交还池子：提出人自己（或管理员）可以撤回，撤回即把认领权还给他——
    需求讨论本来就是产品那一段的活。
    """
    req = await _get_req(db, req_id)
    _reject_bug_doc(req)
    if me.id not in (req.claimant_id, req.proposer_id) and not me.is_admin:
        raise HTTPException(403, "只有认领人或提出人可撤回定稿")
    if req.status not in ("pool", "claimed"):
        raise HTTPException(400, "方案已定稿，需求文档不能撤回")
    doc = await db.get(RequirementDoc, doc_id)
    if not doc or doc.requirement_id != req_id:
        raise HTTPException(404, "文档不存在")
    rows = (await db.scalars(select(RequirementDoc).where(RequirementDoc.requirement_id == req_id))).all()
    for d in rows:
        d.is_final = False
    if req.proposer_id:
        req.claimant_id, req.proposer_id, req.status = req.proposer_id, None, "claimed"
    await db.commit()
    return {"ok": True}


@router.delete("/{req_id}/docs/{doc_id}")
async def delete_doc(
    req_id: int,
    doc_id: int,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    """删除需求文档版本：仅认领人或管理员可删；方案定稿（进入开发）后文档随任务锁定。"""
    req = await _get_req(db, req_id)
    _reject_bug_doc(req)
    if req.claimant_id != me.id and not me.is_admin:
        raise HTTPException(403, "只有认领人或管理员可删除需求文档")
    if req.status not in ("pool", "claimed"):
        raise HTTPException(400, "方案已定稿，需求文档不能删除")
    doc = await db.get(RequirementDoc, doc_id)
    if not doc or doc.requirement_id != req_id:
        raise HTTPException(404, "文档不存在")
    await db.delete(doc)
    await db.commit()
    return {"ok": True}


@router.post("/{req_id}/docs/from-ai")
async def create_doc_from_ai(
    req_id: int,
    body: RequirementDocIn,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    """人点「采用为文档」：把需求讨论里 AI 给出的正文落成新版本（非定稿）。"""
    req = await _get_req(db, req_id)
    _reject_bug_doc(req)
    if req.claimant_id != me.id and not me.is_admin:
        raise HTTPException(403, "只有认领人可采用文档")
    if req.status in ("confirmed", "archived", "online"):
        raise HTTPException(400, "需求已定稿")
    if await _has_final_doc(db, req.id):
        raise HTTPException(400, "需求文档已定稿，不能再修改")
    content = body.content.strip()
    if not content:
        raise HTTPException(400, "文档内容为空")
    raw = content.encode()
    docs = (
        await db.scalars(
            select(RequirementDoc)
            .where(RequirementDoc.requirement_id == req.id)
            .order_by(RequirementDoc.version)
        )
    ).all()
    latest = docs[-1] if docs else None
    # 连点两下且内容与最新版完全相同：复用该版，不重复快照
    if latest and latest.content == raw:
        return {
            "id": latest.id,
            "filename": latest.filename,
            "version": latest.version,
            "is_final": latest.is_final,
            "created": False,
        }
    nxt = (latest.version if latest else 0) + 1
    # AI 产出的是 Markdown：统一 .md 后缀，预览/节点解析都走文本路径
    stem = latest.filename.rsplit(".", 1)[0] if latest else "需求文档"
    filename = f"{stem}.md"
    doc = RequirementDoc(
        requirement_id=req.id, filename=filename, content=raw, version=nxt, is_final=False
    )
    db.add(doc)
    await db.commit()
    await db.refresh(doc)
    return {
        "id": doc.id,
        "filename": filename,
        "version": nxt,
        "is_final": False,
        "created": True,
    }


@router.get("/{req_id}/docs/{doc_id}/download")
async def download_doc(
    req_id: int,
    doc_id: int,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> Response:
    """UI 下载/预览原始字节（docx 预览靠它在前端转 html）。"""
    await _get_req_open(db, req_id, me)
    doc = await db.get(RequirementDoc, doc_id)
    if not doc or doc.requirement_id != req_id:
        raise HTTPException(404, "文档不存在")
    from urllib.parse import quote

    return Response(
        doc.content,
        media_type="application/octet-stream",
        headers={"content-disposition": f"attachment; filename*=UTF-8''{quote(doc.filename)}"},
    )


@router.get("/{req_id}/docs")
async def list_docs(
    req_id: int, db: AsyncSession = Depends(get_db), me: Person = Depends(current_person)
) -> list[dict]:
    await _get_req_open(db, req_id, me)
    # 只取字节长度，不把文档全文（docx 可达数 MB）读进内存
    rows = (
        await db.execute(
            select(
                RequirementDoc.id,
                RequirementDoc.filename,
                RequirementDoc.version,
                RequirementDoc.is_final,
                func.length(RequirementDoc.content).label("size"),
            )
            .where(RequirementDoc.requirement_id == req_id)
            .order_by(RequirementDoc.id)
        )
    ).all()
    return [
        {
            "id": d.id,
            "filename": d.filename,
            "size": d.size or 0,
            "version": d.version,
            "is_final": d.is_final,
        }
        for d in rows
    ]


@router.get("/{req_id}/docs/{doc_id}")
async def get_doc(
    req_id: int, doc_id: int, db: AsyncSession = Depends(get_db), me: Person = Depends(current_person)
) -> dict:
    await _get_req_open(db, req_id, me)
    doc = await db.get(RequirementDoc, doc_id)
    if not doc or doc.requirement_id != req_id:
        raise HTTPException(404, "文档不存在")
    # 文本格式给预览；docx 是原始字节，预览走下载接口（对话时 runner 下载原文件交给模型解析）
    if doc.filename.endswith((".md", ".txt", ".markdown")):
        content = doc.content.decode("utf-8", errors="replace")
    else:
        content = ""
    return {"id": doc.id, "filename": doc.filename, "content": content}


@router.get("/{req_id}/plan-versions")
async def list_plan_versions(
    req_id: int, db: AsyncSession = Depends(get_db), me: Person = Depends(current_person)
) -> list[dict]:
    """方案版本史：人在对话里点「采用此方案」才成版；finalize 标记定稿。"""
    await _get_req_open(db, req_id, me)
    rows = (
        await db.scalars(
            select(PlanVersion).where(PlanVersion.requirement_id == req_id).order_by(PlanVersion.id)
        )
    ).all()
    return [
        {
            "id": v.id,
            "version": v.version,
            "is_final": v.is_final,
            "created_at": str(v.created_at),
            "content": v.content,
        }
        for v in rows
    ]


@router.post("/{req_id}/plan-versions")
async def create_plan_version(
    req_id: int,
    body: PlanVersionIn,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    """人点「采用此方案」：把对话里标记块的正文落成一个方案版本。

    连点两下且内容与最新版完全相同（且未定稿）时复用同一版，不重复快照。
    """
    req = await _get_req(db, req_id)
    if req.claimant_id != me.id and not me.is_admin:
        raise HTTPException(403, "只有认领人可采用方案")
    if req.status in ("confirmed", "archived", "online"):
        raise HTTPException(400, "需求已定稿")
    content = body.content.strip()
    if not content:
        raise HTTPException(400, "方案内容为空")
    latest = await db.scalar(
        select(PlanVersion)
        .where(PlanVersion.requirement_id == req.id)
        .order_by(PlanVersion.version.desc())
        .limit(1)
    )
    if latest and latest.content == content and not latest.is_final:
        return {"id": latest.id, "version": latest.version, "created": False}
    nxt = (await db.scalar(select(func.max(PlanVersion.version)).where(PlanVersion.requirement_id == req.id)) or 0) + 1
    version = PlanVersion(requirement_id=req.id, version=nxt, content=content)
    db.add(version)
    await db.commit()
    await db.refresh(version)
    out = {"id": version.id, "version": version.version, "created": True}
    if get_settings().egm_auto_review:
        await _auto_review_on_adopt(db, req, version)
    return out


@router.post("/{req_id}/claim", response_model=RequirementOut)
async def claim(
    req_id: int, db: AsyncSession = Depends(get_db), me: Person = Depends(current_person)
) -> RequirementOut:
    req = await _get_req(db, req_id)
    if req.status not in ("pool",):
        raise HTTPException(400, f"需求当前状态 {req.status} 不可认领")
    project = await db.get(System, req.system_id)
    gm = await db.scalar(
        select(GroupMember).where(GroupMember.group_id == project.group_id, GroupMember.person_id == me.id)
    )
    if not gm and not me.is_admin:
        raise HTTPException(403, "只有该研发组成员可认领")

    # Bug 没有需求文档阶段，直接由开发认领做方案；普通需求按文档定稿分两段
    if not me.is_admin:
        if req.req_type == "bug":
            need, why = "dev", "Bug 直接进入方案阶段，只能由开发认领"
        else:
            need, why = (
                ("dev", "需求已定稿，只能由开发认领")
                if await _has_final_doc(db, req.id)
                else ("product", "需求未定稿，只能由产品认领")
            )
        if need not in (me.roles or []):
            raise HTTPException(403, why)

    req.claimant_id = me.id
    req.status = "claimed"
    await db.commit()
    return req_to_out(
        req,
        me,
        systems=await _linked_systems(db, req),
        plan_text=await _plan_fallback(db, req),
    )


# ---------- Bug 反馈 ----------


def _plan_title(r: Requirement) -> str:
    """列出 Bug 反馈各轮方案名称：取方案正文第一个标题，没有就用需求标题。"""
    m = re.search(r"^#{1,3}\s+(.+)$", r.plan_md or "", re.M)
    return m.group(1).strip() if m else r.title


@router.get("/{req_id}/bug-rounds")
async def list_bug_rounds(
    req_id: int, db: AsyncSession = Depends(get_db), me: Person = Depends(current_person)
) -> list[dict]:
    """同一根需求下的全部 Bug 反馈轮次（含当前需求自己所在轮）。"""
    req = await _get_req_open(db, req_id, me)
    root, seen = req, {req.id}
    while root.parent_requirement_id and len(seen) < 50:
        parent = await db.get(Requirement, root.parent_requirement_id)
        if not parent or parent.id in seen:
            break
        root, _ = parent, seen.add(parent.id)

    rounds: list[Requirement] = []
    frontier, visited = [root.id], {root.id}
    while frontier:
        kids = (
            await db.scalars(
                select(Requirement)
                .where(Requirement.parent_requirement_id.in_(frontier))
                .order_by(Requirement.bug_round, Requirement.id)
            )
        ).all()
        frontier = []
        for k in kids:
            if k.id in visited:
                continue
            visited.add(k.id)
            rounds.append(k)
            frontier.append(k.id)
    rounds.sort(key=lambda r: (r.bug_round or 0, r.id))
    task_map: dict[int, DevTask] = {}
    if rounds:
        tasks = (
            await db.scalars(
                select(DevTask)
                .where(DevTask.requirement_id.in_([r.id for r in rounds]))
                .order_by(DevTask.id)
            )
        ).all()
        for t in tasks:
            task_map.setdefault(t.requirement_id, t)
    return [
        {
            "id": r.id,
            "code": r.code,
            "title": r.title,
            "plan_title": _plan_title(r),
            "status": r.status,
            "bug_round": r.bug_round or 0,
            "created_at": str(r.created_at) if r.created_at else None,
            "task_id": task_map[r.id].id if r.id in task_map else None,
            "task_code": task_map[r.id].code if r.id in task_map else None,
        }
        for r in rounds
    ]


async def _bug_chain_root_and_leaf(
    db: AsyncSession, req: Requirement
) -> tuple[Requirement, Requirement]:
    """找到反馈链的根需求与当前最新一轮（叶子）需求。"""
    root, seen, guard = req, {req.id}, 0
    while root.parent_requirement_id and guard < 50:
        parent = await db.get(Requirement, root.parent_requirement_id)
        if not parent or parent.id in seen:
            break
        root = parent
        seen.add(parent.id)
        guard += 1
    leaf, visited = root, {root.id}
    while True:
        kid = await db.scalar(
            select(Requirement)
            .where(
                Requirement.parent_requirement_id == leaf.id,
                Requirement.id.notin_(visited),
            )
            .order_by(Requirement.bug_round.desc(), Requirement.id.desc())
        )
        if not kid:
            break
        leaf = kid
        visited.add(kid.id)
    return root, leaf


@router.post("/{req_id}/bug-feedback")
async def create_bug_feedback(
    req_id: int,
    body: BugFeedbackIn,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    """对已上线需求反馈 Bug：生成子 bug 需求、快照迭代分支并直接进入方案对话。"""
    req = await _get_req_open(db, req_id, me)
    if req.claimant_id != me.id and not me.is_admin:
        raise HTTPException(403, "只有认领人可反馈 Bug")
    root, parent = await _bug_chain_root_and_leaf(db, req)
    if parent.status != "online":
        raise HTTPException(400, "只有已上线的需求才能反馈 Bug")
    content = body.content.strip()
    if not content:
        raise HTTPException(400, "Bug 反馈内容不能为空")
    fallback_title = next((ln.strip() for ln in content.splitlines() if ln.strip()), "Bug 反馈")
    title = ((body.title or "").strip() or fallback_title)[:200]

    systems = await _linked_systems(db, parent)
    project = await db.get(System, parent.system_id)
    snapshot = await snapshot_iteration_branches(db, root, systems)
    code = await next_requirement_code(db, project.code_prefix)
    child = Requirement(
        system_id=parent.system_id,
        code=code,
        title=title,
        description=content,
        req_type="bug",
        status="pool",
        parent_requirement_id=parent.id,
        bug_round=(parent.bug_round or 0) + 1,
        iteration_branches=snapshot,
    )
    db.add(child)
    await db.flush()
    parent_links = (
        await db.scalars(
            select(RequirementSystem)
            .where(RequirementSystem.requirement_id == parent.id)
            .order_by(RequirementSystem.id)
        )
    ).all()
    if parent_links:
        for rs in parent_links:
            db.add(RequirementSystem(requirement_id=child.id, system_id=rs.system_id, role=rs.role))
    else:
        db.add(RequirementSystem(requirement_id=child.id, system_id=parent.system_id, role="primary"))
    gm = await db.scalar(
        select(GroupMember).where(
            GroupMember.group_id == project.group_id, GroupMember.person_id == me.id
        )
    )
    if me.is_admin or ("dev" in (me.roles or []) and gm):
        child.claimant_id = me.id
        child.status = "claimed"
    await db.commit()
    await db.refresh(child)

    message_error = None
    if child.claimant_id == me.id:
        try:
            await post_plan_message(
                child.id, PlanMessageIn(content=content, mode="plan"), db, me
            )
        except HTTPException as e:
            await db.rollback()
            message_error = e.detail
            child = await db.get(Requirement, child.id) or child

    claimant = await db.get(Person, child.claimant_id) if child.claimant_id else None
    return {
        "requirement": {
            **req_to_out(
                child,
                claimant,
                project,
                systems=await _linked_systems(db, child),
                plan_text=await _plan_fallback(db, child),
            ),
            "can_open": True,
            "can_claim": _can_claim(child, me, False),
        },
        "message_error": message_error,
    }


# ---------- plan 会话 ----------


_CRG_RULE = """[代码检索] 仓库检索优先用 code-review-graph 的 MCP 工具（mcp__code-review-graph__* 已在工具列表里，直接调用，无需探测；不要一上来就用 Grep/Read 关键词搜索）：
- 按现象/语义找入口与实现 → mcp__code-review-graph__semantic_search_nodes_tool（向量+关键词混合，必要时 include_source）；
- 查调用链、callers/callees、相关测试 → mcp__code-review-graph__query_graph_tool；
- 评估一处改动的跨文件影响面 → mcp__code-review-graph__get_impact_radius_tool；
- 不知从哪查起 → mcp__code-review-graph__get_minimal_context_tool。
多仓时查关联仓必须在调用里传 repo_root=<该仓在本机的基线绝对路径>（主仓可省略），每个关联仓都要实际检索，不能只看主仓就下结论。
只有 CRG 工具报错或明确不可用时才降级用 Read/Grep/Glob/LS/LSP 查源文件（都支持绝对路径），并在回答里说明降级原因与未覆盖范围，禁止静默退回关键字搜索。符号级定位补查可用 LSP。不要用 Bash 做 ls/cat/find/grep/sed/wc/git 等检索，也不要 cd 或 &&/; 拼接命令——无头会话里这些都会触发权限审批被拒并白耗轮次。Bash 只用于有知识工具/技能工具时的 curl。"""


_PLAN_RULE = """[先判断意图] 只有纯问候、致谢、确认（如「你好」「谢谢」「收到」）才按普通对话简短回答、不调用工具。
只要在问技术问题或让做事，回答前必须先查团队知识：
- 系统提示里有 <knowledge_tools> 时，严格按块里给的资源 url 和 x-tdai-service-id 头用 curl 调 tools/list、tools/call 查 wiki/设计知识；不要猜地址、换 host 试探。没有 <knowledge_tools> 只影响 wiki 查询，不影响使用已配置的 code-review-graph MCP。
- 设计意图 / 背景 / 用法 / 规范（「怎么用」「为什么这么设计」）→ 先查 wiki 资源（有 <knowledge_tools> 时）；
- 结构 / 符号 / 调用链 / 影响面 → 先查 CRG 图谱/向量工具。
""" + _CRG_RULE + """
有知识工具或 CRG 命中时查过再答；只读 README、pom 或凭印象就下结论算不合格。资源没有命中或调不通时才回退仓库检索。
[多仓要求] 需求可能关联多个仓库（见下方仓库清单），改动可能落在任一仓：
- 逐仓实际检索：CRG 查关联仓传 repo_root=<该仓在本机的基线绝对路径>（主仓可省略）；需要看源码行时再 Glob/Grep/Read（传绝对路径）。不要只查主仓就下结论。
- 方案必须包含「## 改动点（按仓库）」一节：每个仓库一个 ### 小节，标题写仓库 path（可附简短说明）；每个 ### 小节的第一行必须显式写「**是否有改动**：是」或「**是否有改动**：否」。标记为「是」的小节列出该仓要改的文件/符号与原因（仓内个别文件无需改动不影响整仓标记为「是」）；标记为「否」的小节写清无改动及原因，不要列出改动项。平台按该标记决定定稿时给哪些仓建开发任务。
- 方案必须包含「## 接口契约」一节：跨仓接口/消息/数据结构的字段、方向、兼容策略；没有跨仓契约写「无」。
- 只依据一个仓的代码下结论时，必须显式标注「未核实（仅看了 <仓 path>）」，不要当成已确认结论。
- 声称已落地/保留的改动必须指出所在分支/commit 或文件证据；不得假设。
[输出约定]
1) 给出方案时，把方案正文（完整、可独立阅读的 Markdown）放在下面两行标记之间，标记各占一行：
<!-- vega:plan:begin -->
…方案内容…
<!-- vega:plan:end -->
2) 需要用户在几个选项之间做决定时（只在真正需要拍板时），输出一个提问块，选项 2~4 个：
<!-- vega:ask:begin -->
{"question": "要问的问题", "options": [{"label": "选项名", "desc": "一句说明"}]}
<!-- vega:ask:end -->
本轮只讨论技术方案，不涉及需求文档。
讨论、确认、反问不要写进方案标记；本轮没有方案/问题就不要写对应标记。"""


_EGM_RULE = """[EGM 设计模式]
本轮由 /egm 技能接管，按技能要求把产物写进 EGM 产物目录的文件（brainstorm → concepts_brief.md，draft → design_draft.md），不要在聊天里整篇粘贴。
聊天只写一两句进度或问题；需要用户在几个选项间拍板时，输出提问块（选项 2~4 个）：
<!-- vega:ask:begin -->
{"question": "要问的问题", "options": [{"label": "选项名", "desc": "一句说明"}]}
<!-- vega:ask:end -->
不要再输出 vega:plan 标记块——平台会直接把 design_draft.md 作为可采用的方案卡片。
声称已落地/保留的改动必须指出所在分支/commit 或文件证据；不得假设。
本轮只讨论技术方案，不涉及需求文档。"""


_DOC_RULE = """[先判断意图] 只有纯问候、致谢、确认（如「你好」「谢谢」「收到」）才按普通对话简短回答、不调用工具。
只要在问技术问题或让做事，回答前必须先查团队知识：
- 系统提示里有 <knowledge_tools> 时，严格按块里给的资源 url 和 x-tdai-service-id 头用 curl 调 tools/list、tools/call 查 wiki/设计知识；不要猜地址、换 host 试探。没有 <knowledge_tools> 只影响 wiki 查询，不影响使用已配置的 code-review-graph MCP。
- 设计意图 / 背景 / 用法 / 规范（「怎么用」「为什么这么设计」）→ 先查 wiki 资源（有 <knowledge_tools> 时）；
- 结构 / 符号 / 调用链 / 影响面 → 先查 CRG 图谱/向量工具。
""" + _CRG_RULE + """
有知识工具或 CRG 命中时查过再答；只读 README、pom 或凭印象就下结论算不合格。资源没有命中或调不通时才回退仓库检索。
[多仓要求] 需求可能关联多个仓库：写需求文档时按仓给出证据（仓库 path → 现状/影响点），
每个仓库都用 CRG/源码实际检索（查关联仓时 repo_root 传该仓基线绝对路径），
不要用一个仓的结论代表全部仓；没读过的仓标注「未核实」。
[输出约定]
1) 这轮讨论需求本身。需要给出/修订需求文档时，把完整的需求文档正文（可独立阅读的 Markdown）放在下面两行标记之间，标记各占一行：
<!-- vega:doc:begin -->
…完整需求文档…
<!-- vega:doc:end -->
2) 需要用户在几个选项之间做决定时（只在真正需要拍板时），输出一个提问块，选项 2~4 个：
<!-- vega:ask:begin -->
{"question": "要问的问题", "options": [{"label": "选项名", "desc": "一句说明"}]}
<!-- vega:ask:end -->
讨论、反问不要写进文档标记；本轮没有给出文档就不要写标记。"""


async def _has_final_doc(db: AsyncSession, req_id: int) -> bool:
    return bool(
        await db.scalar(
            select(RequirementDoc.id)
            .where(RequirementDoc.requirement_id == req_id, RequirementDoc.is_final.is_(True))
            .limit(1)
        )
    )


async def _plan_review_doc_ready(db: AsyncSession, req: Requirement) -> bool:
    """能否进入方案评审：Bug 没有需求文档阶段直接放行；普通需求必须有定稿文档。"""
    return req.req_type == "bug" or await _has_final_doc(db, req.id)


def _reject_bug_doc(req: Requirement) -> None:
    """Bug 没有需求文档阶段，文档相关接口一律拒绝。"""
    if req.req_type == "bug":
        raise HTTPException(400, "Bug 没有需求文档，直接进行方案设计")


async def _plan_context(db: AsyncSession, req: Requirement) -> str:
    """首轮注入的需求上下文（仓库清单）。文档不注入文本——runner 下载到节点
    （原始文件下载到节点，并把文档/附件目录加进模型可读范围），由模型按路径用 document skills 解析。"""
    systems = await _linked_systems(db, req)
    parts = [f"{'Bug' if req.req_type == 'bug' else '需求'}：{req.code}《{req.title}》"]
    if len(systems) > 1:
        parts.append(f"跨 {len(systems)} 个仓库的需求（改动可能分布在多个仓，逐仓核对）：")
        parts.extend(
            f"- {s.path}（{s.name}，{'主仓' if s.id == req.system_id else '关联仓'}，"
            f"默认分支 {s.default_branch}）"
            for s in systems
        )
    elif systems:
        s = systems[0]
        parts.append(f"项目：{s.path}（默认分支 {s.default_branch}）")
    if req.description:
        parts.append(f"描述：{req.description}")
    return "\n".join(parts)


# 方案评审/返工派发在请求链路内查 GitLab：单次查询与每仓总预算都设短超时，
# 避免断网时（connect 10s + retry 退避）把请求挂几分钟；超时按降级路径处理。
GITLAB_REPO_QUERY_TIMEOUT_S = 8.0
REPO_BASELINE_BUDGET_S = 10.0


async def _gitlab_query(factory, timeout: float, label: str):
    """短超时包装 GitLab 查询：超时/异常返回 None，由调用方走既有降级路径。"""
    if timeout <= 0:
        log.warning("%s：每仓基线查询预算已用尽，跳过", label)
        return None
    budget = min(timeout, GITLAB_REPO_QUERY_TIMEOUT_S)
    try:
        return await asyncio.wait_for(factory(), timeout=budget)
    except asyncio.TimeoutError:
        log.warning("%s 超时（>%.1fs），按降级处理", label, budget)
        return None
    except Exception:  # noqa: BLE001 查询失败按既有降级路径处理
        log.warning("%s 失败，按降级处理", label, exc_info=True)
        return None


async def _repo_payloads(
    db: AsyncSession, req: Requirement, group: DevGroup, *, resolve_baseline: bool = True
) -> list[dict]:
    """下发给 runner 的仓库清单；顶层 git_http_url/default_branch 仍取主仓（旧 runner 兼容）。

    resolve_baseline=True（方案评审等）时为每仓固定 base_ref/base_sha，并在返工时附上
    上一轮 MR 摘要（改动文件清单），避免评审按默认分支 HEAD 误判「已落地」。
    GitLab 查询受单次 8s / 每仓 10s 总预算约束，超时降级为无基线/空改动清单。
    """
    base = (group.gitlab_base_url or "").rstrip("/")
    systems = await _linked_systems(db, req)
    token = (
        decrypt(get_settings().secret_key, group.gitlab_token_enc)
        if group.gitlab_token_enc
        else None
    )
    gl = (
        GitlabClient(group.gitlab_base_url, token)
        if resolve_baseline and token and group.gitlab_base_url
        else None
    )
    out: list[dict] = []
    async with contextlib.AsyncExitStack() as stack:
        client = await stack.enter_async_context(client_ctx()) if gl else None
        for s in systems:
            deadline = time.monotonic() + REPO_BASELINE_BUDGET_S
            item = {
                "system_id": s.id,
                "name": s.name,
                "path": s.path,
                "role": "primary" if s.id == req.system_id else "related",
                "git_http_url": f"{base}/{s.path}.git",
                "default_branch": s.default_branch,
            }
            if not resolve_baseline:
                item["base_ref"] = task_base_branch(req, s)
                item["base_sha"] = None
                out.append(item)
                continue
            remaining = deadline - time.monotonic()
            baseline = None
            if remaining > 0:
                try:
                    baseline = await asyncio.wait_for(
                        previous_mr_baseline(db, req, s, group),
                        timeout=max(0.05, remaining),
                    )
                except asyncio.TimeoutError:
                    log.warning(
                        "解析仓库 %s 上一轮 MR 基线超时（每仓预算 %.1fs），按无历史基线处理",
                        s.path,
                        REPO_BASELINE_BUDGET_S,
                    )
                    baseline = None
            else:
                log.warning("解析仓库 %s 上一轮 MR 基线：每仓预算已用尽，跳过", s.path)
            if baseline:
                base_ref = baseline.get("base_branch") or task_base_branch(req, s)
                base_sha = baseline.get("base_sha")
                mr_iid = baseline.get("mr_iid") or baseline.get("merged_mr_iid")
                changed_files: list[str] = []
                if gl and client and mr_iid:
                    remaining = deadline - time.monotonic()
                    changes = await _gitlab_query(
                        lambda: gl.mr_changes(client, s.gitlab_project_id, mr_iid),
                        remaining,
                        f"查询上一轮 MR !{mr_iid} 改动文件（req={req.id} project={s.path}）",
                    )
                    for c in changes or []:
                        path = c.get("new_path") or c.get("old_path")
                        if path and path not in changed_files:
                            changed_files.append(path)
                item["base_ref"] = base_ref
                item["base_sha"] = base_sha
                item["previous_mr"] = {
                    "mr_iid": mr_iid,
                    "branch": base_ref,
                    "sha": base_sha,
                    "changed_files": changed_files[:50],
                }
            else:
                base_ref = task_base_branch(req, s)
                base_sha = None
                if gl and client:
                    remaining = deadline - time.monotonic()
                    base_sha = await _gitlab_query(
                        lambda: gl.branch_head_sha(
                            client, s.gitlab_project_id, base_ref
                        ),
                        remaining,
                        f"查询基线分支 {s.path}@{base_ref} head（req={req.id}）",
                    )
                item["base_ref"] = base_ref
                item["base_sha"] = base_sha
            out.append(item)
    return out


@router.post("/{req_id}/plan/attachments")
async def upload_plan_attachment(
    req_id: int,
    file: UploadFile,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    """先上传拿 id，发消息时用 attachment_ids 绑到那一轮；未绑定的附件不下发 runner。"""
    req = await _get_req(db, req_id)
    if req.claimant_id != me.id and not me.is_admin:
        raise HTTPException(403, "只有认领人可上传附件")
    if req.status in ("confirmed", "archived", "online"):
        raise HTTPException(400, "需求已定稿")
    name = (file.filename or "attachment").replace("\\", "/").rsplit("/", 1)[-1] or "attachment"
    raw = await file.read()
    if not raw:
        raise HTTPException(400, "空文件")
    if len(raw) > _MAX_ATTACHMENT_BYTES:
        raise HTTPException(400, f"单个附件不能超过 {_MAX_ATTACHMENT_BYTES // 1024 // 1024}MB")
    pending = await db.scalar(
        select(func.count())
        .select_from(PlanAttachment)
        .where(
            PlanAttachment.requirement_id == req.id,
            PlanAttachment.uploaded_by == me.id,
            PlanAttachment.message_id.is_(None),
        )
    )
    if (pending or 0) >= _MAX_ATTACHMENTS:
        raise HTTPException(400, f"一次最多 {_MAX_ATTACHMENTS} 个附件")
    att = PlanAttachment(
        requirement_id=req.id,
        uploaded_by=me.id,
        filename=name,
        mime=file.content_type or "application/octet-stream",
        size=len(raw),
        content=raw,
    )
    db.add(att)
    await db.commit()
    await db.refresh(att)
    return _attachment_out(att)


async def _ensure_online_runner(db: AsyncSession, req: Requirement) -> None:
    """没有在线 Runner 就拒发：任务只会一直 queued，前端「已等待 N 秒」永远不结束。
    心跳 30s 一次，90s 没心跳视为离线（与节点列表同一口径）。"""
    cutoff = utcnow() - timedelta(seconds=HEARTBEAT_OFFLINE_S)
    q = select(RunnerNode.id).where(RunnerNode.last_heartbeat > cutoff)
    if req.plan_runner_id:  # 粘住的节点不在线时别的节点也领不走
        q = q.where(RunnerNode.id == req.plan_runner_id)
    if await db.scalar(q.limit(1)) is not None:
        return
    raise HTTPException(
        409,
        "需求绑定的 Runner 节点已离线，消息未发送"
        if req.plan_runner_id
        else "没有在线的 Runner 节点，消息未发送",
    )


async def _last_plan_pick(db: AsyncSession, req_id: int) -> tuple[str | None, str | None]:
    """方案讨论最后一条用户消息显式选择的团队/专家；未选返回 (None, None)。

    只在方案对话里显式选了 team+agent 时启用 AM，不回退系统/研发组默认配置。
    """
    row = (
        await db.execute(
            select(PlanMessage.team_id, PlanMessage.agent_id)
            .where(
                PlanMessage.requirement_id == req_id,
                PlanMessage.mode == "plan",
                PlanMessage.role == "user",
            )
            .order_by(PlanMessage.id.desc())
            .limit(1)
        )
    ).first()
    if row is None or not (row[0] and row[1]):
        return None, None
    return row[0], row[1]


@router.post("/{req_id}/plan/messages")
async def post_plan_message(
    req_id: int,
    body: PlanMessageIn,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    """用户发言 → 入队 plan_turn（粘性路由到首接 runner）。"""
    req = await _get_req(db, req_id)
    if req.claimant_id != me.id and not me.is_admin:
        raise HTTPException(403, "只有认领人可对话")
    if req.status in ("confirmed", "archived", "online"):
        raise HTTPException(400, "需求已定稿")

    # Bug 直接聊方案；普通需求在文档定稿前只能聊需求（AI 可改文档）
    allowed = "plan" if (req.req_type == "bug" or await _has_final_doc(db, req.id)) else "requirement"
    mode = body.mode or allowed
    if mode != allowed:
        if req.req_type == "bug":
            raise HTTPException(400, "Bug 没有需求文档，请直接进行方案讨论")
        raise HTTPException(
            400,
            "需求文档已定稿，请切换到方案讨论"
            if mode == "requirement"
            else "需求文档未定稿，请先讨论并定稿需求文档",
        )

    egm = body.egm
    if egm and mode != "plan":
        raise HTTPException(400, "EGM 设计技能只在方案讨论里可用（需求文档定稿后）")

    project = await db.get(System, req.system_id)
    group = await db.get(DevGroup, project.group_id)
    person = await db.get(Person, req.claimant_id)

    # 附件必须是自己刚上传、还没被别的消息用掉的；随消息绑定后 runner 才会拿到。
    # 只查元数据：图片字节留给 runner 按需下载，别在发消息时全读进内存。
    atts = []
    if body.attachment_ids:
        ids = list(dict.fromkeys(body.attachment_ids))
        if len(ids) > _MAX_ATTACHMENTS:
            raise HTTPException(400, f"一次最多 {_MAX_ATTACHMENTS} 个附件")
        atts = (
            await db.execute(
                select(
                    PlanAttachment.id,
                    PlanAttachment.requirement_id,
                    PlanAttachment.message_id,
                    PlanAttachment.uploaded_by,
                    PlanAttachment.filename,
                    PlanAttachment.mime,
                    PlanAttachment.size,
                )
                .where(PlanAttachment.id.in_(ids))
                .order_by(PlanAttachment.id)
            )
        ).all()
        if len(atts) != len(ids):
            raise HTTPException(400, "附件不存在")
        for a in atts:
            if a.requirement_id != req.id or a.message_id is not None or a.uploaded_by != me.id:
                raise HTTPException(400, "附件无效或已发送")

    # 换团队/专家 = 换上下文：新开一条会话，并把该模式之前的聊天记录整体带过去
    # （历史来自已落库的消息，前端照常显示，不删不改）
    cur_team = body.team_id or None
    cur_agent = body.agent_id or None
    prev = (
        await db.execute(
            select(PlanMessage.team_id, PlanMessage.agent_id)
            .where(
                PlanMessage.requirement_id == req.id,
                PlanMessage.mode == mode,
                PlanMessage.role == "user",
            )
            .order_by(PlanMessage.id.desc())
            .limit(1)
        )
    ).first()
    switched = prev is not None and (prev[0], prev[1]) != (cur_team, cur_agent)

    # 粘住的节点被删了（换机/重建）：自愈——解绑并把两条会话一并作废，
    # 本轮从新会话重来（下面会把该模式历史整体带上）；任务不带 sticky，
    # 任何在线节点都能认领，认领时再重新固化绑定。
    node_lost = False
    if req.plan_runner_id and await db.get(RunnerNode, req.plan_runner_id) is None:
        req.plan_runner_id = None
        req.req_session_id = None
        req.plan_session_id = None
        node_lost = True

    await _ensure_online_runner(db, req)

    # 两种讨论各用一条 session；团队/专家由输入框逐轮显式指定，留空不使用 AM
    if mode == "requirement":
        first = switched or not req.req_session_id
        if first:
            req.req_session_id = gen_session_id()
        session_id = req.req_session_id
        rule = _DOC_RULE
    else:
        first = switched or not req.plan_session_id
        if first:
            req.plan_session_id = gen_session_id()
        session_id = req.plan_session_id
        rule = _EGM_RULE if egm else _PLAN_RULE
    resume = not first
    # 只在输入框显式选择时启用 AM，不回退系统/研发组默认（那套只给 AI 开发任务用）
    team_id = cur_team
    agent_id = cur_agent

    # 新会话（换团队/专家、换节点、或 session 缺失）都把该模式历史整体带过去让模型接续；
    # 之后的轮次只发输入框里的单条消息。
    history = ""
    if first:
        past = (
            await db.scalars(
                select(PlanMessage)
                .where(PlanMessage.requirement_id == req.id, PlanMessage.mode == mode)
                .order_by(PlanMessage.id)
            )
        ).all()
        history = "\n\n".join(
            f"{'用户' if m.role == 'user' else 'AI'}：{m.content}" for m in past if m.content
        )

    target = resolve_llm(person, group)
    # 输入框下面选了思考级别就只覆盖本轮，不改人员/研发组的落库配置
    if body.effort:
        target.effort = body.effort
    env = build_claude_env(
        target,
        team_id=team_id,
        # 团队+专家必须首轮就一起下发：proxy 的 headerAutoSelect 只有 team/agent
        # 都在账号可见列表里命中才直接注册会话；只带 team 而该团队有多个专家时，
        # proxy 会发 AskUserQuestion 让用户选专家，claude -p 里该工具被禁用，
        # 这一轮直接报错作废（换专家后的新会话同此）
        agent_id=agent_id,
        user_key=am_user_key(person),
        conversation_id=session_id,
    )
    if first:
        parts = [await _plan_context(db, req)]
        if team_id and agent_id:
            # 模型看不到 HTTP 头：本轮显式绑定的 AM 团队/专家写进上下文，
            # 否则被问「你现在用的哪个团队/专家」只能回不知道。优先写中文名，取不到退回 id
            tname, aname = await am_names(db, person, team_id, agent_id)
            parts.append(
                f"agent-memory 绑定：团队 {tname or team_id}，专家 {aname or agent_id}"
            )
        if history:
            why = "换团队/专家" if switched else "切换运行节点" if node_lost else None
            head = f"[{why}前的聊天记录，供接续]" if why else "[此前的聊天记录，供接续]"
            parts.append(f"{head}\n{history}")
        parts.append(f"用户：{body.content}")
        prompt = "\n\n---\n".join(parts)
    else:
        prompt = body.content
    # 每轮都带：续聊与 runner「会话失效重建」的重试轮共用同一 prompt
    prompt = f"{prompt}\n\n{rule}"
    all_docs = (
        await db.scalars(
            select(RequirementDoc)
            .where(RequirementDoc.requirement_id == req.id)
            .order_by(RequirementDoc.version)
        )
    ).all()
    # 方案讨论只下发定稿版；需求讨论只给最新一版（多版同名文件在节点上会互相覆盖）
    docs = [d for d in all_docs if d.is_final] if mode == "plan" else all_docs[-1:]
    # 用户消息带 mode：前端按模式隔离历史；团队/专家一并留痕，刷新后输入框恢复上次选择
    msg = PlanMessage(
        requirement_id=req.id,
        role="user",
        content=body.content,
        mode=mode,
        team_id=body.team_id or None,
        agent_id=body.agent_id or None,
        author_id=me.id,
    )
    db.add(msg)
    await db.flush()
    if atts:
        await db.execute(
            update(PlanAttachment)
            .where(PlanAttachment.id.in_([a.id for a in atts]))
            .values(message_id=msg.id)
        )

    payload: dict = {
        "requirement_id": req.id,
        "session_id": session_id,
        "resume": resume,
        "prompt": prompt,
        "mode": mode,
        # 逐轮生效的 claude 权限模式（输入框下面的选择器），runner 原样传给 --permission-mode
        "permission_mode": body.permission_mode,
        "docs": [{"id": d.id, "filename": d.filename} for d in docs],
        "attachments": [
            {"id": a.id, "filename": a.filename, "mime": a.mime, "size": a.size} for a in atts
        ],
    }
    if egm:
        payload["egm"] = egm
        if egm == "brainstorm":
            payload["egm_target"] = f"{req.title}：{req.description or ''}".strip("：") or req.title
        elif egm == "resolve":
            if body.review_id:
                review = await db.get(PlanReview, body.review_id)
                if not review or review.requirement_id != req.id:
                    raise HTTPException(404, "评审不存在")
            else:
                review = await db.scalar(
                    select(PlanReview)
                    .where(PlanReview.requirement_id == req.id, PlanReview.status == "done")
                    .order_by(PlanReview.id.desc())
                    .limit(1)
                )
            if not review or review.status != "done" or not review.report_md:
                raise HTTPException(400, "没有可用的评审报告，请先跑一轮 Goldfish 评审")
            version = await db.get(PlanVersion, review.plan_version_id) if review.plan_version_id else None
            payload["egm_review_id"] = review.id
            payload["egm_findings"] = review.report_md
            payload["egm_design_md"] = version.content if version else ""
    if req.plan_runner_id:
        payload["sticky_runner_id"] = req.plan_runner_id

    # 只读问答跑在项目基线目录（worktree 借不到按绝对路径索引的 CRG 图）。
    # 组没配 GitLab 就不下发仓库，runner 退化为只带文档。
    secrets = {"claude_env": env}
    token = decrypt(get_settings().secret_key, group.gitlab_token_enc)
    if group.gitlab_base_url and token:
        payload["repos"] = await _repo_payloads(db, req, group, resolve_baseline=False)
        # 顶层仍给主仓：旧 runner 只认这两个字段，新 runner 优先读 repos
        payload["git_http_url"] = payload["repos"][0]["git_http_url"]
        payload["default_branch"] = payload["repos"][0]["default_branch"]
        secrets["git_token"] = token

    task = await enqueue(
        db,
        type="plan_turn",
        payload=payload,
        secrets=secrets,
        requirement_id=req.id,
        status="queued",
    )
    await db.commit()
    return {"task_id": task.id, "session_id": session_id, "mode": mode}


# 评审运行中超过这个秒数没有任何新事件就视为「长时间无响应」，前端配合停止/重试提示
REVIEW_STALL_SECONDS = 300


def _as_utc(dt: datetime | None) -> datetime | None:
    """SQLite 读回 naive、PG 读回 aware，统一补成 UTC 再比较/相减。"""
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _iso(dt: datetime | None) -> str | None:
    d = _as_utc(dt)
    return d.isoformat() if d else None


def _clip(text: object, limit: int = 400) -> str:
    s = str(text or "").strip()
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _event_summary(ev: PlanEvent) -> dict:
    """把 plan_event 压成前端可直接展示的一行摘要，避免把大 payload 全量下发。"""
    p = ev.payload or {}
    kind = ev.kind
    tool = None
    subtype = None
    text = ""
    is_error = False
    if kind == "tool_use":
        tool = str(p.get("name") or "")
        raw_input = p.get("input")
        if isinstance(raw_input, str):
            text = raw_input
        else:
            try:
                text = json.dumps(raw_input, ensure_ascii=False)
            except (TypeError, ValueError):
                text = str(raw_input)
    elif kind == "tool_result":
        content = p.get("content")
        if isinstance(content, list):
            parts = []
            for item in content:
                if isinstance(item, dict) and item.get("text") is not None:
                    parts.append(str(item.get("text")))
                else:
                    parts.append(str(item))
            text = "\n".join(parts)
        else:
            text = str(content or "")
        is_error = bool(p.get("is_error"))
    elif kind == "thinking":
        text = str(p.get("text") or "")
    elif kind == "raw":
        subtype = str(p.get("subtype") or "")
        text = str(
            p.get("description")
            or p.get("summary")
            or p.get("message")
            or p.get("error")
            or p.get("tool_name")
            or subtype
        )
    elif kind == "usage":
        usage = p.get("usage") or {}
        text = f"in {usage.get('input_tokens', 0)} / out {usage.get('output_tokens', 0)}"
    return {
        "seq": ev.seq,
        "kind": kind,
        "subtype": subtype,
        "tool": tool,
        "text": _clip(text),
        "is_error": is_error,
        "at": _iso(ev.created_at),
    }


# 同一需求的方案评审创建串行化：进程内 asyncio 锁挡住并发请求/自动+手动同时触发，
# PG 下再加 requirement 行锁挡住多进程/多 worker；不新增表字段或索引。
_plan_review_locks: dict[int, asyncio.Lock] = {}


def _plan_review_lock(req_id: int) -> asyncio.Lock:
    lock = _plan_review_locks.get(req_id)
    if lock is None:
        lock = asyncio.Lock()
        _plan_review_locks[req_id] = lock
    return lock


async def _lock_requirement_row(db: AsyncSession, req_id: int) -> None:
    if db.get_bind().dialect.name == "postgresql":
        await db.execute(select(Requirement.id).where(Requirement.id == req_id).with_for_update())


async def _active_plan_review(
    db: AsyncSession, requirement_id: int, plan_version_id: int, mode: str
) -> PlanReview | None:
    """同需求 + 同方案版本 + 同模式，且评审 running、关联任务仍 queued/claimed/running。"""
    rows = (
        await db.execute(
            select(PlanReview, RunnerTask)
            .join(RunnerTask, RunnerTask.id == PlanReview.runner_task_id)
            .where(
                PlanReview.requirement_id == requirement_id,
                PlanReview.plan_version_id == plan_version_id,
                PlanReview.status == "running",
                RunnerTask.status.in_(("queued", "claimed", "running")),
            )
            .order_by(PlanReview.id.desc())
        )
    ).all()
    for review, task in rows:
        if ((task.payload or {}).get("review_mode") or "light") == mode:
            return review
    return None


def _build_progress(
    r: PlanReview,
    task: RunnerTask | None,
    node: RunnerNode | None,
    *,
    events_count: int,
    tool_calls: int,
    last_event: PlanEvent | None,
    now: datetime,
) -> dict:
    started = _as_utc(task.claimed_at or task.enqueued_at) if task else None
    started = started or _as_utc(r.created_at)
    last_activity = (_as_utc(last_event.created_at) if last_event else None) or started
    heartbeat = _as_utc(node.last_heartbeat) if node else None
    task_status = task.status if task else None
    runner_online = None
    if task and task.runner_id:
        runner_online = bool(
            heartbeat and (now - heartbeat).total_seconds() <= HEARTBEAT_OFFLINE_S
        )
    idle = max(0.0, (now - last_activity).total_seconds()) if last_activity else 0.0
    stalled = False
    if r.status == "running":
        if task is None or task_status == "queued":
            stalled = idle > REVIEW_STALL_SECONDS
        elif task_status in ("failed", "cancelled"):
            # 任务已结束但评审行没收尾（异常遗留）：按无响应处理，让用户能停止/重试
            stalled = True
        else:
            stalled = runner_online is False or idle > REVIEW_STALL_SECONDS
    finished = _as_utc(task.finished_at) if task else None
    end = now if r.status == "running" else (finished or _as_utc(r.updated_at) or now)
    elapsed = int(max(0.0, (end - started).total_seconds())) if started else 0
    if r.status != "running":
        phase = r.status
    elif task is None or task_status == "queued":
        phase = "queued"
    elif task_status in ("failed", "cancelled") or stalled:
        phase = "stalled"
    elif events_count == 0:
        phase = "preparing"
    else:
        phase = "running"
    return {
        "phase": phase,
        "task_status": task_status,
        "elapsed_seconds": elapsed,
        "started_at": _iso(started),
        "last_activity_at": _iso(last_activity),
        "events_count": events_count,
        "tool_calls": tool_calls,
        "last_event": _event_summary(last_event) if last_event else None,
        "stalled": stalled,
        "stalled_for_seconds": int(idle) if stalled else None,
        "runner_online": runner_online,
        "heartbeat_at": _iso(heartbeat),
    }


async def _review_outs(db: AsyncSession, reviews: list[PlanReview]) -> list[dict]:
    """批量组装评审输出（含实时进度）：任务/节点/事件统计各一次查询，避免列表 N+1。"""
    task_ids = [r.runner_task_id for r in reviews if r.runner_task_id]
    tasks: dict[int, RunnerTask] = {}
    nodes: dict[int, RunnerNode] = {}
    counts: dict[int, int] = {}
    tools: dict[int, int] = {}
    last_evs: dict[int, PlanEvent] = {}
    if task_ids:
        for t in (
            await db.scalars(select(RunnerTask).where(RunnerTask.id.in_(task_ids)))
        ).all():
            tasks[t.id] = t
        node_ids = {t.runner_id for t in tasks.values() if t.runner_id}
        if node_ids:
            for n in (
                await db.scalars(select(RunnerNode).where(RunnerNode.id.in_(node_ids)))
            ).all():
                nodes[n.id] = n
        agg = (
            await db.execute(
                select(
                    PlanEvent.runner_task_id,
                    func.count(PlanEvent.id),
                    func.sum(case((PlanEvent.kind == "tool_use", 1), else_=0)),
                )
                .where(PlanEvent.runner_task_id.in_(task_ids))
                .group_by(PlanEvent.runner_task_id)
            )
        ).all()
        for tid, cnt, tool_cnt in agg:
            counts[tid] = int(cnt or 0)
            tools[tid] = int(tool_cnt or 0)
        sub = (
            select(
                PlanEvent.runner_task_id.label("tid"),
                func.max(PlanEvent.seq).label("mseq"),
            )
            .where(PlanEvent.runner_task_id.in_(task_ids))
            .group_by(PlanEvent.runner_task_id)
            .subquery()
        )
        for ev in (
            await db.scalars(
                select(PlanEvent).join(
                    sub,
                    (PlanEvent.runner_task_id == sub.c.tid) & (PlanEvent.seq == sub.c.mseq),
                )
            )
        ).all():
            last_evs[ev.runner_task_id] = ev
    now = utcnow()
    out: list[dict] = []
    for r in reviews:
        tid = r.runner_task_id
        task = tasks.get(tid) if tid else None
        node = nodes.get(task.runner_id) if task and task.runner_id else None
        progress = _build_progress(
            r,
            task,
            node,
            events_count=counts.get(tid, 0) if tid else 0,
            tool_calls=tools.get(tid, 0) if tid else 0,
            last_event=last_evs.get(tid) if tid else None,
            now=now,
        )
        mode = (task.payload or {}).get("review_mode") if task else None
        out.append(
            {
                "id": r.id,
                "requirement_id": r.requirement_id,
                "plan_version_id": r.plan_version_id,
                "status": r.status,
                "report_md": r.report_md,
                "blockers": r.blocker_count,
                "findings": r.findings or [],
                "mode": mode or "light",
                "runner_task_id": r.runner_task_id,
                "created_at": str(r.created_at) if r.created_at else None,
                "updated_at": _iso(r.updated_at),
                "progress": progress,
            }
        )
    return out


async def _review_out(db: AsyncSession, r: PlanReview) -> dict:
    return (await _review_outs(db, [r]))[0]
async def _enqueue_plan_review(
    db: AsyncSession, req: Requirement, version: PlanVersion, *, trigger: str, mode: str = "light"
) -> tuple[PlanReview, bool]:
    """建评审行并投 egm_review 任务；手动按钮与「采用即评审」共用同一条链路。

    已有同版本同模式进行中的评审时直接返回已有那条（created=False），不重复建评审/任务。
    """
    async with _plan_review_lock(req.id):
        await _lock_requirement_row(db, req.id)
        existing = await _active_plan_review(db, req.id, version.id, mode)
        if existing is not None:
            return existing, False
        project = await db.get(System, req.system_id)
        group = await db.get(DevGroup, project.group_id)
        person = await db.get(Person, req.claimant_id) if req.claimant_id else None
        # 评审沿用方案讨论最后一条用户消息的显式选择；未选则不使用 AM，不回退系统/研发组
        team_id, agent_id = await _last_plan_pick(db, req.id)
        env = build_claude_env(
            resolve_llm(person, group),
            team_id=team_id,
            agent_id=agent_id,
            user_key=am_user_key(person),
            conversation_id=gen_session_id(),
        )
        review = PlanReview(requirement_id=req.id, plan_version_id=version.id, status="running")
        db.add(review)
        await db.flush()
        docs = (
            await db.scalars(
                select(RequirementDoc)
                .where(RequirementDoc.requirement_id == req.id, RequirementDoc.is_final.is_(True))
                .order_by(RequirementDoc.version)
            )
        ).all()
        payload: dict = {
            "requirement_id": req.id,
            "egm_review_id": review.id,
            "design_md": version.content,
            # light = 单评委一轮直评（默认）；egm = 完整 Goldfish 多评委
            "review_mode": mode,
            "trigger": trigger,  # auto / manual：报告留痕，便于排查自动触发是否生效
            # 定稿需求文档随评审下发：runner 下载到节点并加入模型可读范围，用来核对 PRD 功能覆盖
            "docs": [{"id": d.id, "filename": d.filename} for d in docs],
        }
        secrets = {"claude_env": env}
        token = decrypt(get_settings().secret_key, group.gitlab_token_enc)
        if group.gitlab_base_url and token:
            payload["repos"] = await _repo_payloads(db, req, group)
            payload["git_http_url"] = payload["repos"][0]["git_http_url"]
            payload["default_branch"] = payload["repos"][0]["default_branch"]
            secrets["git_token"] = token
        # 评审行与任务同一事务提交：避免 runner_task_id 落库前被并发请求看成「无关联任务」
        task = await enqueue(
            db,
            type="egm_review",
            payload=payload,
            secrets=secrets,
            requirement_id=req.id,
            status="queued",
            commit=False,
        )
        review.runner_task_id = task.id
        await db.commit()
        return review, True


async def _auto_review_on_adopt(db: AsyncSession, req: Requirement, version: PlanVersion) -> None:
    """采用方案即自动送 Goldfish 评审；投递失败只记日志，绝不影响「采用」本身。"""
    try:
        if not await _plan_review_doc_ready(db, req):
            log.info("需求 %s 文档未定稿，跳过自动评审 version=%s", req.id, version.id)
            return
        review, created = await _enqueue_plan_review(db, req, version, trigger="auto")
        if not created:
            log.info(
                "需求 %s 方案版本 %s 已有进行中评审 review=%s，跳过自动评审",
                req.id,
                version.id,
                review.id,
            )
            return
        log.info("需求 %s 采用方案版本 %s，自动投递评审 review=%s", req.id, version.id, review.id)
    except Exception:
        await db.rollback()
        log.exception("需求 %s 自动评审投递失败（采用方案不受影响）", req.id)


@router.post("/{req_id}/plan/review", response_model=PlanReviewOut)
async def create_plan_review(
    req_id: int,
    body: PlanReviewIn,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    """发起 Goldfish 评审：零上下文的独立任务，评审指定（缺省最新）方案版本。

    不进方案会话——评审的全部价值来自独立上下文；报告落库，前端抽屉回看。
    同一版本同模式已有进行中评审时返回已有那条，不再重复建。
    """
    req = await _get_req(db, req_id)
    if req.claimant_id != me.id and not me.is_admin:
        raise HTTPException(403, "只有认领人可发起评审")
    if not await _plan_review_doc_ready(db, req):
        raise HTTPException(400, "需求文档未定稿，先定稿再评审方案")
    if body.plan_version_id:
        version = await db.get(PlanVersion, body.plan_version_id)
        if not version or version.requirement_id != req.id:
            raise HTTPException(404, "方案版本不存在")
    else:
        version = await db.scalar(
            select(PlanVersion)
            .where(PlanVersion.requirement_id == req.id)
            .order_by(PlanVersion.id.desc())
            .limit(1)
        )
    if not version:
        raise HTTPException(400, "还没有方案版本，先在对话里采用一版方案")
    review, _created = await _enqueue_plan_review(
        db, req, version, trigger="manual", mode=("egm" if body.mode == "egm" else "light")
    )
    return await _review_out(db, review)


@router.get("/{req_id}/plan/reviews", response_model=list[PlanReviewOut])
async def list_plan_reviews(
    req_id: int,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> list[dict]:
    req = await _get_req_open(db, req_id, me)
    rows = (
        await db.scalars(
            select(PlanReview)
            .where(PlanReview.requirement_id == req.id)
            .order_by(PlanReview.id.desc())
        )
    ).all()
    return await _review_outs(db, list(rows))


@router.get("/{req_id}/plan/reviews/{review_id}/events", response_model=PlanReviewEventsOut)
async def list_plan_review_events(
    req_id: int,
    review_id: int,
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    """评审最近的过程事件（思考/工具调用/子代理进度），供抽屉在无完整报告时展示进展。"""
    req = await _get_req_open(db, req_id, me)
    review = await db.get(PlanReview, review_id)
    if not review or review.requirement_id != req.id:
        raise HTTPException(404, "评审不存在")
    events: list[dict] = []
    if review.runner_task_id:
        rows = (
            await db.scalars(
                select(PlanEvent)
                .where(PlanEvent.runner_task_id == review.runner_task_id)
                .order_by(PlanEvent.seq.desc())
                .limit(limit)
            )
        ).all()
        events = [_event_summary(e) for e in reversed(rows)]
    return {"review_id": review.id, "status": review.status, "events": events}


@router.post("/{req_id}/plan/reviews/{review_id}/cancel", response_model=PlanReviewOut)
async def cancel_plan_review(
    req_id: int,
    review_id: int,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    """取消进行中的方案评审：评审置 cancelled，关联 runner_task 置 cancelled（runner 轮询到后杀 claude）。"""
    req = await _get_req(db, req_id)
    if req.claimant_id != me.id and not me.is_admin:
        raise HTTPException(403, "只有认领人可取消评审")
    async with _plan_review_lock(req.id):
        await _lock_requirement_row(db, req.id)
        review = await db.scalar(
            select(PlanReview)
            .where(PlanReview.id == review_id, PlanReview.requirement_id == req.id)
            .with_for_update()
        )
        if not review:
            raise HTTPException(404, "评审不存在")
        if review.status == "cancelled":
            return await _review_out(db, review)
        if review.status != "running":
            raise HTTPException(400, f"评审已结束（{review.status}），不能取消")
        review.status = "cancelled"
        task = await db.get(RunnerTask, review.runner_task_id) if review.runner_task_id else None
        if task and task.status in ("queued", "claimed", "running"):
            task.status = "cancelled"
            task.error = "用户取消评审"
            task.finished_at = utcnow()
        await db.commit()
        out = await _review_out(db, review)
    bus.publish(req.id, {"type": "plan_review_done", "mode": "plan", "review": out})
    return out


@router.delete("/{req_id}/plan/reviews/{review_id}")
async def delete_plan_review(
    req_id: int,
    review_id: int,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    """删除一条已结束的方案评审记录；保留关联 runner_task 供审计，运行中必须先停止。"""
    req = await _get_req(db, req_id)
    if req.claimant_id != me.id and not me.is_admin:
        raise HTTPException(403, "只有认领人可删除评审")
    async with _plan_review_lock(req.id):
        await _lock_requirement_row(db, req.id)
        review = await db.scalar(
            select(PlanReview)
            .where(PlanReview.id == review_id, PlanReview.requirement_id == req.id)
            .with_for_update()
        )
        if not review:
            raise HTTPException(404, "评审不存在")
        if review.status == "running":
            raise HTTPException(400, "评审进行中，请先停止评审")
        await db.delete(review)
        await db.commit()
    bus.publish(
        req.id,
        {"type": "plan_review_deleted", "mode": "plan", "review_id": review_id},
    )
    return {"ok": True}


@router.post("/{req_id}/plan/stop")
async def stop_plan_turn(
    req_id: int,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    """停止本轮生成：立即落一条「已停止」消息，runner 轮询到 cancelled 后杀掉 claude。"""
    req = await _get_req(db, req_id)
    if req.claimant_id != me.id and not me.is_admin:
        raise HTTPException(403, "只有认领人可操作")
    task = await db.scalar(
        select(RunnerTask)
        .where(
            RunnerTask.requirement_id == req.id,
            RunnerTask.type == "plan_turn",
            RunnerTask.status.in_(("queued", "claimed", "running")),
        )
        .order_by(RunnerTask.id.desc())
        .limit(1)
    )
    if not task:
        raise HTTPException(400, "当前没有进行中的对话")
    mode = (task.payload or {}).get("mode", "plan")
    task.status = "cancelled"
    task.error = "用户停止"
    task.finished_at = utcnow()
    # 落库而不是只发直播帧：刷新/重连后最后一条是 assistant，前端才不会一直转圈
    msg = PlanMessage(requirement_id=req.id, role="assistant", content="⏹ 已停止本轮生成", mode=mode)
    db.add(msg)
    await db.flush()
    await db.execute(
        update(PlanEvent)
        .where(PlanEvent.runner_task_id == task.id, PlanEvent.message_id.is_(None))
        .values(message_id=msg.id)
    )
    events = [
        _evt_out(e)
        for e in (
            await db.scalars(select(PlanEvent).where(PlanEvent.message_id == msg.id).order_by(PlanEvent.seq))
        ).all()
    ]
    await db.commit()
    bus.publish(
        req.id,
        {
            "type": "plan_done",
            "message": {"id": msg.id, "role": "assistant", "content": msg.content, "mode": mode, "events": events},
        },
    )
    return {"ok": True, "task_id": task.id}


@router.post("/{req_id}/plan/clear")
async def clear_plan_session(
    req_id: int,
    body: PlanClearIn,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    """清除会话（类似 /clear）：置空该模式的 claude session 并删掉它的聊天记录。

    文档与方案版本不动；下一轮按首轮处理，会重新初始化会话并带上需求上下文。
    """
    req = await _get_req(db, req_id)
    if req.claimant_id != me.id and not me.is_admin:
        raise HTTPException(403, "只有认领人可操作")
    running = await db.scalar(
        select(RunnerTask.id)
        .where(
            RunnerTask.requirement_id == req.id,
            RunnerTask.type == "plan_turn",
            RunnerTask.status.in_(("queued", "claimed", "running")),
        )
        .limit(1)
    )
    if running:
        raise HTTPException(400, "本轮还在生成，请先停止再清除会话")
    ids = list(
        await db.scalars(
            select(PlanMessage.id).where(PlanMessage.requirement_id == req.id, PlanMessage.mode == body.mode)
        )
    )
    if ids:
        await db.execute(delete(PlanEvent).where(PlanEvent.message_id.in_(ids)))
        await db.execute(delete(PlanAttachment).where(PlanAttachment.message_id.in_(ids)))
        await db.execute(delete(PlanMessage).where(PlanMessage.id.in_(ids)))
    if body.mode == "requirement":
        req.req_session_id = None
    else:
        req.plan_session_id = None
    await db.commit()
    return {"ok": True, "mode": body.mode, "cleared": len(ids)}


def _evt_out(e: PlanEvent) -> dict:
    """回放事件统一带 kind：归一化块（kind=thinking/tool_use/tool_result）payload 自带，
    system 事件（task_started / hook_* / compact_boundary …）只有 type/subtype，
    这里补上 raw 并原样塞进 event 字段，与直播帧 plan_raw 同构——
    否则前端认不出该往哪个渲染分支走，只能丢或当原始 JSON 铺出来。"""
    if (e.payload or {}).get("kind"):
        return e.payload
    return {**e.payload, "kind": "raw", "event": e.payload}


_MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024
_MAX_ATTACHMENTS = 10


def _attachment_out(a: PlanAttachment) -> dict:
    return {"id": a.id, "filename": a.filename, "mime": a.mime, "size": a.size}


async def _attachments_by_message(
    db: AsyncSession, req_id: int, msg_ids: list[int]
) -> dict[int, list[dict]]:
    if not msg_ids:
        return {}
    rows = (
        await db.execute(
            select(
                PlanAttachment.id,
                PlanAttachment.message_id,
                PlanAttachment.filename,
                PlanAttachment.mime,
                PlanAttachment.size,
            )
            .where(PlanAttachment.requirement_id == req_id, PlanAttachment.message_id.in_(msg_ids))
            .order_by(PlanAttachment.id)
        )
    ).all()
    out: dict[int, list[dict]] = {}
    for r in rows:
        out.setdefault(r.message_id, []).append(
            {"id": r.id, "filename": r.filename, "mime": r.mime, "size": r.size}
        )
    return out


async def _authors_by_message(db: AsyncSession, rows: list[PlanMessage]) -> dict[int, dict]:
    """user 消息的作者信息（一次查完，避免逐条查 person）。"""
    ids = {m.author_id for m in rows if m.author_id}
    if not ids:
        return {}
    people = (await db.scalars(select(Person).where(Person.id.in_(ids)))).all()
    return {
        p.id: {"author_id": p.id, "author_name": p.name, "author_avatar": p.avatar} for p in people
    }


def _author_out(m: PlanMessage, authors: dict[int, dict]) -> dict:
    return authors.get(m.author_id) or {
        "author_id": m.author_id,
        "author_name": None,
        "author_avatar": None,
    }


async def _events_by_message(db: AsyncSession, req_id: int, msg_ids: list[int]) -> dict[int, list[dict]]:
    if not msg_ids:
        return {}
    rows = (
        await db.scalars(
            select(PlanEvent)
            .where(PlanEvent.requirement_id == req_id, PlanEvent.message_id.in_(msg_ids))
            .order_by(PlanEvent.seq)
        )
    ).all()
    out: dict[int, list[dict]] = {}
    for e in rows:
        if e.message_id is None:
            continue
        out.setdefault(e.message_id, []).append(_evt_out(e))
    return out


@router.get("/{req_id}/plan/messages")
async def list_plan_messages(
    req_id: int,
    mode: Literal["requirement", "plan"] | None = Query(None),
    limit: int | None = Query(None, ge=1, le=1000),
    before_id: int | None = Query(None),
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> list[dict]:
    """不传 limit/before_id 返回全量（老行为）；传 limit 取最近 limit 条（仍按 id 升序返回），
    before_id 用于向前翻页（只取 id < before_id 的消息）。响应仍是数组，字段不变。"""
    await _get_req_open(db, req_id, me)
    stmt = select(PlanMessage).where(PlanMessage.requirement_id == req_id)
    if mode:
        stmt = stmt.where(PlanMessage.mode == mode)
    if before_id is not None:
        stmt = stmt.where(PlanMessage.id < before_id)
    if limit is not None:
        rows = list((await db.scalars(stmt.order_by(PlanMessage.id.desc()).limit(limit))).all())
        rows.reverse()
    else:
        rows = (await db.scalars(stmt.order_by(PlanMessage.id))).all()
    events = await _events_by_message(db, req_id, [m.id for m in rows])
    atts = await _attachments_by_message(db, req_id, [m.id for m in rows])
    authors = await _authors_by_message(db, rows)
    return [
        {
            "id": m.id,
            "role": m.role,
            "content": m.content,
            "mode": m.mode,
            "team_id": m.team_id,
            "agent_id": m.agent_id,
            "created_at": str(m.created_at),
            # 该轮思考/工具过程：前端按消息重放思考链（刷新后不丢）
            "events": events.get(m.id, []),
            "attachments": atts.get(m.id, []),
            # 用户消息的作者；历史消息 author_id 为空，前端显示「未记录」
            **_author_out(m, authors),
        }
        for m in rows
    ]


@router.get("/{req_id}/plan/stream")
async def plan_stream(
    req_id: int,
    mode: Literal["requirement", "plan"] | None = Query(None),
    authorization: str = Header(default=""),
) -> StreamingResponse:
    """SSE：先回放历史，再实时推 runner 回传的事件。mode 用于隔离两种讨论的历史与直播。

    这里不能用请求级 db 依赖：FastAPI 的 yield 依赖要等响应流结束才关闭，
    SSE 一开几个小时，那条会话就会一直 idle in transaction 并攥着表锁（生产上卡过 DDL）。
    鉴权与回放都各用一次性 session，查完即关。
    """
    async with sessionmaker()() as db:
        me = await current_person(authorization=authorization, db=db)
        await _get_req_open(db, req_id, me)  # 权限在建流前判，否则前端拿到 200 才慢慢发现没数据

    async def gen():
        q = bus.subscribe(req_id)
        try:
            async with sessionmaker()() as db:
                stmt = select(PlanMessage).where(PlanMessage.requirement_id == req_id)
                if mode:
                    stmt = stmt.where(PlanMessage.mode == mode)
                rows = (await db.scalars(stmt.order_by(PlanMessage.id))).all()
                events = await _events_by_message(db, req_id, [m.id for m in rows])
                atts = await _attachments_by_message(db, req_id, [m.id for m in rows])
                authors = await _authors_by_message(db, rows)
                record = [
                    {
                        "type": "message",
                        "id": m.id,
                        "role": m.role,
                        "content": m.content,
                        "mode": m.mode,
                        "team_id": m.team_id,
                        "agent_id": m.agent_id,
                        "events": events.get(m.id, []),
                        "attachments": atts.get(m.id, []),
                        **_author_out(m, authors),
                    }
                    for m in rows
                ]
                # 断线/刷新时本轮可能还在跑：已产生的过程事件也补发，否则重连后
                # 只剩一个空加载泡，看起来像卡死
                pending: list[dict] = []
                last = rows[-1] if rows else None
                if last and last.role == "user":
                    task = await db.scalar(
                        select(RunnerTask)
                        .where(
                            RunnerTask.requirement_id == req_id,
                            RunnerTask.type == "plan_turn",
                            RunnerTask.status.in_(("claimed", "running")),
                        )
                        .order_by(RunnerTask.id.desc())
                        .limit(1)
                    )
                    if task and (not mode or (task.payload or {}).get("mode", "plan") == mode):
                        erows = (
                            await db.scalars(
                                select(PlanEvent)
                                .where(PlanEvent.runner_task_id == task.id, PlanEvent.message_id.is_(None))
                                .order_by(PlanEvent.seq)
                            )
                        ).all()
                        pending = [_evt_out(e) for e in erows]
            for rec in record:
                yield f"data: {json.dumps(rec, ensure_ascii=False)}\n\n"
            yield f"data: {json.dumps({'type': 'ready', 'pending_events': pending}, ensure_ascii=False)}\n\n"
            while True:
                try:
                    evt = await asyncio.wait_for(q.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                # 微调线程事件走自己的 SSE 与 fine_tune_event，不混进方案对话流
                if evt.get("fine_tune"):
                    continue
                # 带 mode 且与订阅模式不符的直播帧丢弃；老事件不带 mode 时照旧透传
                if mode and evt.get("mode") and evt["mode"] != mode:
                    continue
                yield f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"
                if evt.get("type") in ("plan_done", "plan_error"):
                    # 会话仍可继续多轮，流保持打开由前端按需关闭
                    pass
        finally:
            bus.unsubscribe(req_id, q)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache"},
    )


async def latest_review_for_version(db: AsyncSession, version_id: int) -> PlanReview | None:
    """该方案版本最新一条评审（按 id 倒序）。"""
    return await db.scalar(
        select(PlanReview)
        .where(PlanReview.plan_version_id == version_id)
        .order_by(PlanReview.id.desc())
        .limit(1)
    )


async def assert_version_review_passed(
    db: AsyncSession, req: Requirement, version: PlanVersion
) -> tuple[bool, str, PlanReview | None]:
    """定稿硬门禁：该版本最新评审必须 done、0 阻塞项，且没有更新的评审在跑。"""
    review = await latest_review_for_version(db, version.id)
    if review is None:
        return False, "该方案版本尚未完成评审", None
    if review.status != "done":
        return False, "方案评审进行中/未完成", review
    if review.blocker_count > 0:
        return False, f"方案评审有 {review.blocker_count} 个阻塞项，需先修订", review
    newer_running = await db.scalar(
        select(PlanReview.id)
        .where(
            PlanReview.requirement_id == req.id,
            PlanReview.status == "running",
            PlanReview.id > review.id,
        )
        .limit(1)
    )
    if newer_running:
        return False, "有更新的评审进行中", review
    return True, "", review


async def dispatch_plan_version(
    db: AsyncSession,
    req: Requirement,
    version: PlanVersion,
    *,
    actor_id: int | None = None,
    rework: bool = False,
) -> list[DevTask]:
    """唯一「定稿 + 按改动点建任务 + 入队」入口（人工定稿与返工定稿共用）。

    rework=True 用于返工定稿：按各仓「本轮返工是否有改动」标记选仓（返工方案是完整修订版，
    整份方案的改动点不代表本轮要改）；旧方案缺该标记时回退整份方案改动点口径。
    """
    systems = await _linked_systems(db, req)
    if not systems:
        raise HTTPException(400, "需求未关联系统")
    # 方案明确标注无改动的仓不建任务；没写/判不出的仓沿用旧行为（建任务）
    scope = (
        parse_rework_scope(version.content, systems)
        if rework
        else parse_plan_scope(version.content, systems)
    )
    if rework and not scope.rework_marked:
        log.info(
            "rework dispatch req=%s 方案无本轮返工改动标记，回退按整份方案改动点判定",
            req.id,
        )
    active = [s for s in systems if scope.statuses.get(s.id, UNKNOWN) != NO_CHANGE]
    skipped = [s for s in systems if scope.statuses.get(s.id, UNKNOWN) == NO_CHANGE]
    if not active:
        raise HTTPException(400, "方案明确所有关联系统均无改动，未创建开发任务")

    req.plan_md = version.content
    req.status = "confirmed"
    for v in (
        await db.scalars(select(PlanVersion).where(PlanVersion.requirement_id == req.id))
    ).all():
        v.is_final = v.id == version.id

    # 定稿 → 按需要迭代的关联仓各建一个任务：一个任务的 branch/MR 只能落在一个仓库，
    # 每仓一个任务才能让 webhook、分支前缀、MR 目标分支各按自己的仓走。
    group = await db.get(DevGroup, systems[0].group_id)
    from .tasks import enqueue_dev_task

    if skipped:
        log.info(
            "finalize req=%s skipped no-change systems: %s",
            req.id,
            [s.path or s.name for s in skipped],
        )

    created: list[tuple[DevTask, System]] = []
    for project in active:
        task = DevTask(
            requirement_id=req.id,
            system_id=project.id,
            code=await next_task_code(db, req),
            status="pending",
            creator_id=req.claimant_id or actor_id,
            title=req.title,
            rework_round=req.rework_round or 0,
        )
        db.add(task)
        await db.flush()
        created.append((task, project))
    await db.commit()
    # 没有可派发的 GitLab 身份时留在 pending，原因写进 task.dispatch_error（界面可见）
    for task, project in created:
        pg = group if group and project.group_id == group.id else await db.get(
            DevGroup, project.group_id
        )
        baseline = await previous_mr_baseline(db, req, project, pg)
        await enqueue_dev_task(db, task, req, project, group, base_baseline=baseline)
    await db.commit()
    return [task for task, _ in created]


@router.post("/{req_id}/plan-versions/{version_id}/finalize", response_model=RequirementOut)
async def finalize_plan_version(
    req_id: int,
    version_id: int,
    force: bool = False,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> RequirementOut:
    """方案定稿：最新评审通过（0 阻塞项）才建任务入池；管理员可 force 跳过并留审计。"""
    req = await _get_req(db, req_id)
    if req.claimant_id != me.id and not me.is_admin:
        raise HTTPException(403, "只有认领人可定稿")
    if req.status not in ("pool", "claimed"):
        raise HTTPException(400, f"状态 {req.status} 不可定稿")
    version = await db.get(PlanVersion, version_id)
    if not version or version.requirement_id != req.id:
        raise HTTPException(404, "方案版本不存在")
    if force:
        if not me.is_admin:
            raise HTTPException(403, "只有管理员可强制跳过方案评审")
        # 现无独立审计表：用 warning 级别日志留痕（含操作人/需求/版本）
        log.warning(
            "审计：管理员强制跳过方案评审定稿 req=%s version=%s admin=%s",
            req.id,
            version.id,
            me.id,
        )
    else:
        passed, reason, _review = await assert_version_review_passed(db, req, version)
        if not passed:
            raise HTTPException(409, reason)

    await dispatch_plan_version(db, req, version, actor_id=me.id)
    if force:
        project = await db.get(System, req.system_id)
        group = await db.get(DevGroup, project.group_id) if project else None
        if group:
            claimant = await db.get(Person, req.claimant_id) if req.claimant_id else None
            owners = await project_owners(db, project.id)
            await notify(
                db,
                group,
                f"⚠️ 管理员强制跳过方案评审定稿：{req.code}《{req.title}》\n"
                f"管理员 {me.name} 跳过了方案评审门禁，强制定稿版本 v{version.version} 并派发开发任务。",
                reason="plan_force_finalize",
                mention=merge_mentions(claimant, *owners),
            )
    systems = await _linked_systems(db, req)
    claimant = await db.get(Person, req.claimant_id) if req.claimant_id else None
    primary = systems[0] if systems else await db.get(System, req.system_id)
    return req_to_out(req, claimant, primary, systems=systems)


# ---------- 开发任务 ----------


@router.post("/{req_id}/tasks", response_model=DevTaskOut)
async def create_task(
    req_id: int,
    body: RequirementTaskIn | None = None,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> DevTaskOut:
    req = await _get_req(db, req_id)
    if req.status not in ("confirmed", "online"):
        raise HTTPException(400, "需求未确认，不能建任务")
    if req.status == "online":
        req.status = "confirmed"  # 已上线的需求追加任务 → 回到开发中
    if req.claimant_id != me.id and not me.is_admin:
        raise HTTPException(403, "只有认领人可建任务")
    systems = await _linked_systems(db, req)
    target_id = body.system_id if body and body.system_id else req.system_id
    project = next((s for s in systems if s.id == target_id), None)
    if project is None:
        raise HTTPException(400, "该仓库未关联此需求")
    code = await next_task_code(db, req)
    task = DevTask(
        requirement_id=req.id,
        system_id=project.id,
        code=code,
        status="pending",
        creator_id=req.claimant_id or me.id,
    )
    db.add(task)
    await db.commit()
    await db.refresh(task)
    from .tasks import task_to_out

    return task_to_out(task, system_name=project.name)
