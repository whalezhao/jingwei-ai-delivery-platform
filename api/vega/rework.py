"""方案返工回路：CRG 初审判「需修改」时，由方案阶段的 AM 专家出修订稿后直接定稿派发。

    初审 modify → 方案专家修订 → 自动成版 → 直接定稿并重新派发开发任务（跳过方案评审）

只接 CRG 的 `modify`（代码要改）。`failed` 多半是执行器/网络问题，不该触发返工。
`on_review_done` 保留给仍处于 reviewing 的历史返工状态与方案评审自动修订链。
"""

from __future__ import annotations

import logging
import re

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .config import get_settings
from .crypto import decrypt
from .llm import am_user_key, build_claude_env, resolve_llm
from .models import (
    DevGroup,
    DevTask,
    Person,
    PlanReview,
    PlanVersion,
    Requirement,
    RequirementDoc,
    RunnerTask,
    System,
    utcnow,
)
from .notify import merge_mentions, notify, project_owners
from .numbering import gen_session_id
from .queue import enqueue

log = logging.getLogger(__name__)

MAX_ROUNDS = 2  # MR 初审判 modify → 方案返工的最大轮次
# 方案评审链路自动「修订→复审」最多 1 轮：复审仍有阻塞项就停下转人工，不再自动派下一轮
PLAN_REVIEW_MAX_ROUNDS = 1
_PLAN_BLOCK = re.compile(
    r"<!--\s*vega:plan:begin\s*-->(.*?)<!--\s*vega:plan:end\s*-->", re.DOTALL
)


async def _notify(db: AsyncSession, req: Requirement, head: str, detail: str = "") -> None:
    project = await db.get(System, req.system_id)
    group = await db.get(DevGroup, project.group_id) if project else None
    if not group:
        return
    claimant = await db.get(Person, req.claimant_id) if req.claimant_id else None
    await notify(
        db,
        group,
        f"{head}：{req.code}《{req.title}》" + (f"\n{detail}" if detail else ""),
        reason="plan_rework",
        mention=merge_mentions(claimant, *(await project_owners(db, project.id))),
    )


async def _plan_expert(db: AsyncSession, req: Requirement) -> tuple[str | None, str | None]:
    """方案阶段的 AM 专家：只取方案讨论最后一条用户消息显式选择的 team/agent，
    未选返回 (None, None)，不回退系统/研发组/成员默认。"""
    # 延迟导入：requirements 依赖本模块调用的同一批服务，模块级导入会成环
    from .routers.requirements import _last_plan_pick

    return await _last_plan_pick(db, req.id)


async def _enqueue_rework_turn(db: AsyncSession, req: Requirement, prompt: str) -> None:
    project = await db.get(System, req.system_id)
    group = await db.get(DevGroup, project.group_id)
    claimant = await db.get(Person, req.claimant_id) if req.claimant_id else None
    env = build_claude_env(
        resolve_llm(claimant, group),
        team_id=req.rework_team_id,
        agent_id=req.rework_agent_id,
        user_key=am_user_key(claimant),
        conversation_id=f"vega-rework-{req.id}-{req.rework_round}",
    )
    docs = list(
        (
            await db.scalars(
                select(RequirementDoc).where(RequirementDoc.requirement_id == req.id)
            )
        ).all()
    )
    docs = [d for d in docs if d.is_final] or docs
    payload = {
        "requirement_id": req.id,
        "session_id": gen_session_id(),
        "resume": False,
        "prompt": prompt,
        "mode": "plan",
        "docs": [{"id": d.id, "filename": d.filename} for d in docs],
        "attachments": [],
        # 平台据此在轮次结束时自动成版 + 送复审，不需要人再点「采用」
        "rework": True,
        "rework_round": req.rework_round,
    }
    if req.plan_runner_id:
        payload["sticky_runner_id"] = req.plan_runner_id
    secrets: dict[str, object] = {"claude_env": env}
    token = decrypt(get_settings().secret_key, group.gitlab_token_enc)
    if group.gitlab_base_url and token:
        payload["git_http_url"] = f"{group.gitlab_base_url.rstrip('/')}/{project.path}.git"
        payload["default_branch"] = project.default_branch
        secrets["git_token"] = token
    await enqueue(
        db,
        type="plan_turn",
        payload=payload,
        secrets=secrets,
        requirement_id=req.id,
        status="queued",
    )


def _prompt(req: Requirement, findings: str, *, source: str = "mr") -> str:
    if source == "plan":
        opening = (
            "你是这个需求的技术方案负责人。上一版方案在方案评审中收到阻塞项，"
            "请基于下面列出的评审结论出一份**修订版方案**。"
        )
        reqs = """1. 只修列出的阻塞项；评审建议可一并采纳，但不要扩大改写范围。
2. 禁止顺带重构、全量补测、拆大函数或借修订扩大范围。
3. 每条阻塞项必须逐条回应怎么改+涉及文件+验证方式。
4. 修订后的完整方案必须放在 `<!-- vega:plan:begin -->` 与 `<!-- vega:plan:end -->` 之间，
   平台会用它自动成版并直接派发开发任务。
5. 涉及契约/迁移的结论必须依据代码库现网实现核对，不得假设。
6. 「## 改动点（按仓库）」每个仓 ### 小节必须显式新增一行
   「**本轮返工是否有改动**：是」或「**本轮返工是否有改动**：否（原因）」；
   本轮评审问题不涉及的仓必须标「否」，即使整份方案里该仓仍有改动。
   平台只给本轮标「是」的仓派发开发任务。"""
    else:
        opening = (
            "你是这个需求的技术方案负责人。上一版方案已经实现并提交，但 MR 评审\n"
            "判定不可通过。请基于下面列出的评审问题出一份**修订版方案**。"
        )
        reqs = """1. 你只修复下面列出的评审问题；评审未提到的方案内容保持不变。
2. 禁止顺带重构、全量补测、拆大函数或为了降低 CRG 指标扩大范围。
3. 每条阻塞项必须逐条回应怎么改+涉及文件+验证方式。
4. 修订后的完整方案必须放在 `<!-- vega:plan:begin -->` 与 `<!-- vega:plan:end -->` 之间，
   平台会用它自动成版并直接派发开发任务。
5. 声称已落地/保留的改动必须指出所在分支/commit 或文件证据；不得假设。
6. 「## 改动点（按仓库）」每个仓 ### 小节必须显式新增一行
   「**本轮返工是否有改动**：是」或「**本轮返工是否有改动**：否（原因）」；
   本轮评审问题不涉及的仓必须标「否」，即使整份方案里该仓仍有改动。
   平台只给本轮标「是」的仓派发开发任务。"""
    return f"""{opening}

## 需求
{req.code}《{req.title}》

## 上一版方案
{req.plan_md or '（无）'}

## 评审问题
{findings}

要求：
{reqs}
"""


async def start_rework(
    db: AsyncSession, requirement_id: int, findings: str
) -> bool:
    """CRG 初审 modify → 启动一轮方案返工。已有返工在进行时忽略。"""
    req = await db.get(Requirement, requirement_id)
    if req is None or req.rework_state:
        return False
    if req.rework_round >= MAX_ROUNDS:
        req.rework_state = "blocked"
        await _notify(
            db, req, "⚠️ 返工次数已用尽",
            f"CRG 再次判定不可通过，已到 {MAX_ROUNDS} 轮上限，已停止自动派发，请人工处理。",
        )
        await db.commit()
        return False
    req.rework_round += 1
    req.rework_state = "planning"
    req.rework_team_id, req.rework_agent_id = await _plan_expert(db, req)
    await _enqueue_rework_turn(db, req, _prompt(req, findings))
    await db.commit()
    await _notify(
        db, req, "🔁 方案返工",
        f"CRG 初审不可通过，已请方案专家出修订稿（第 {req.rework_round} 轮）。",
    )
    return True


async def on_plan_turn_done(
    db: AsyncSession, req: Requirement, text: str, payload: dict
) -> bool:
    """返工轮产出：抽方案块 → 成版 → 直接定稿并派发开发任务（跳过方案评审）。"""
    if not payload.get("rework"):
        return False
    match = _PLAN_BLOCK.search(text or "")
    if not match:
        req.rework_state = None
        await _notify(db, req, "⚠️ 方案返工未产出方案块", "已停止自动链路，请人工检查。")
        return False
    content = match.group(1).strip()
    nxt = (
        await db.scalar(
            select(func.max(PlanVersion.version)).where(
                PlanVersion.requirement_id == req.id
            )
        )
        or 0
    ) + 1
    version = PlanVersion(requirement_id=req.id, version=nxt, content=content)
    db.add(version)
    await db.flush()
    tasks = await _finalize_and_dispatch(db, req, version)
    if not tasks:
        # 失败原因与 rework_state 已在 _finalize_and_dispatch 中处理并通知
        return False
    req.rework_state = None
    await _notify(
        db,
        req,
        "✅ 返工方案已直接派发（跳过方案评审）",
        f"第 {req.rework_round} 轮修订稿已定稿并派发开发任务。",
    )
    await db.commit()
    return True


async def _finalize_and_dispatch(
    db: AsyncSession, req: Requirement, version: PlanVersion
) -> list[DevTask]:
    """定稿派发：复用 requirements.dispatch_plan_version 统一派发入口。

    返工轮按各仓「本轮返工是否有改动」标记派发（rework=True）：标「否」的仓即使整份方案
    里仍有改动也不建任务；旧方案缺该标记时回退按整份方案改动点判定。
    未关联系统 / 所有系统本轮无改动时 dispatch 会抛 HTTPException(400)：返工链路来自 runner
    结果回调，这里必须收口并通知人工，不能让异常冒泡成 500 且把 rework_state 卡在 reviewing。
    """
    # 延迟导入：requirements 依赖本模块调用的同一批服务，模块级导入会成环
    from .routers.requirements import dispatch_plan_version

    try:
        return await dispatch_plan_version(
            db, req, version, actor_id=req.claimant_id, rework=True
        )
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
        req.rework_state = None
        await _notify(
            db,
            req,
            "⚠️ 方案评审通过但无法定稿派发",
            f"未创建开发任务：{detail}。请人工处理后重新定稿。",
        )
        await db.commit()
        return []


def _review_findings_text(review: PlanReview) -> str:
    if review.report_md and review.report_md.strip():
        return review.report_md.strip()[:12000]
    lines = []
    for f in review.findings or []:
        item = f or {}
        line = "：".join(
            x
            for x in (
                item.get("title") or "",
                item.get("description") or "",
                item.get("recommendation") or "",
            )
            if x
        )
        if line:
            lines.append(f"- {line}")
    return "\n".join(lines)[:12000]


async def _rollback_forced_finalize(db: AsyncSession, req: Requirement, review: PlanReview) -> None:
    """force 定稿后评审才返回阻塞：任务尚未被认领则自动回退，否则转人工。"""
    n = review.blocker_count
    tasks = list(
        (await db.scalars(select(DevTask).where(DevTask.requirement_id == req.id))).all()
    )
    active = [t for t in tasks if t.status not in ("pending", "queued")]
    if active:
        await _notify(
            db,
            req,
            "⚠️ 方案评审有阻塞，需人工处理",
            f"方案评审发现 {n} 个阻塞项，但已有开发任务进入执行"
            f"（{', '.join(t.code for t in active)}），未自动回退定稿，请人工处理。",
        )
        await db.commit()
        return
    err = f"方案评审有阻塞（{n} 项），已回退定稿，请修订后重新定稿"
    req.status = "claimed"
    for v in (
        await db.scalars(select(PlanVersion).where(PlanVersion.requirement_id == req.id))
    ).all():
        v.is_final = False
    for t in tasks:
        t.status = "failed"
        t.error = err
    rts = (
        await db.scalars(
            select(RunnerTask).where(
                RunnerTask.requirement_id == req.id,
                RunnerTask.status == "queued",
            )
        )
    ).all()
    for rt in rts:
        rt.status = "cancelled"
        rt.error = err
        rt.finished_at = utcnow()
    await _notify(
        db,
        req,
        "⚠️ 方案评审未通过，已自动回退定稿",
        f"方案评审发现 {n} 个阻塞项；已定稿的开发任务尚未被认领，已撤销任务并回退到已认领状态，"
        "请修订方案后重新定稿。",
    )
    await db.commit()


async def on_review_done(db: AsyncSession, review: PlanReview) -> None:
    """Goldfish 复审收尾：无阻塞项 → 定稿派发；仍有 → 再来一轮（受上限约束）。"""
    req = await db.get(Requirement, review.requirement_id)
    if req is None:
        return
    if req.rework_state != "reviewing":
        # 非返工链路（例如管理员 force 定稿后才返回的评审）：只有当前定稿版本的最新一条
        # 评审返回阻塞才异常回退；旧版本或同版本更早的迟到回调只通知人工，避免误伤已派发任务。
        if (
            req.status == "confirmed"
            and req.rework_state not in ("planning", "reviewing")
            and review.status == "done"
            and review.blocker_count > 0
        ):
            final_version = await db.scalar(
                select(PlanVersion)
                .where(
                    PlanVersion.requirement_id == req.id,
                    PlanVersion.is_final.is_(True),
                )
                .order_by(PlanVersion.id.desc())
                .limit(1)
            )
            latest_review = None
            if final_version is not None:
                latest_review = await db.scalar(
                    select(PlanReview)
                    .where(PlanReview.plan_version_id == final_version.id)
                    .order_by(PlanReview.id.desc())
                    .limit(1)
                )
            if (
                final_version is not None
                and review.plan_version_id == final_version.id
                and latest_review is not None
                and latest_review.id == review.id
            ):
                await _rollback_forced_finalize(db, req, review)
            else:
                await _notify(
                    db,
                    req,
                    "⚠️ 方案评审有阻塞，未自动回退，请人工确认",
                    (
                        f"该评审（id={review.id}，版本 id={review.plan_version_id}）不是当前定稿版本"
                        f"（版本 id={final_version.id if final_version else '无'}）的最新评审，"
                        "未执行自动回退。"
                    ),
                )
                await db.commit()
        return
    if review.status != "done":
        req.rework_state = None
        reason_text = (
            "评审执行失败"
            if review.status == "failed"
            else "评审未完成或结果无法解析"
        )
        detail = (review.report_md or "").strip()[:500]
        await _notify(db, req, f"⚠️ 方案评审未完成：{reason_text}", detail)
        await db.commit()
        return
    if review.blocker_count == 0:
        version = await db.get(PlanVersion, review.plan_version_id)
        if version is None:
            req.rework_state = None
            await _notify(db, req, "⚠️ 方案评审未完成：方案版本不存在", "")
            await db.commit()
            return
        tasks = await _finalize_and_dispatch(db, req, version)
        if not tasks:
            # 失败原因与 rework_state 已在 _finalize_and_dispatch 中处理并通知
            return
        req.rework_state = None
        await _notify(
            db,
            req,
            "✅ 方案评审通过（0 阻塞项），已定稿并派发开发任务",
            f"第 {req.rework_round} 轮修订通过评审。",
        )
        await db.commit()
        return
    n = review.blocker_count
    if req.rework_round < PLAN_REVIEW_MAX_ROUNDS:
        req.rework_round += 1
        req.rework_state = "planning"
        # 每轮返工前按最新方案讨论显式选择刷新，避免沿用上一轮的旧团队/专家
        req.rework_team_id, req.rework_agent_id = await _plan_expert(db, req)
        await _enqueue_rework_turn(
            db, req, _prompt(req, _review_findings_text(review), source="plan")
        )
        await _notify(
            db,
            req,
            f"🔴 方案评审未通过：{n} 个阻塞项，进入第 {req.rework_round} 轮修订",
            f"复审仍有 {n} 个阻塞项，已请方案专家继续修订。",
        )
        await db.commit()
        return
    req.rework_state = "blocked"
    await _notify(
        db,
        req,
        f"⚠️ 方案评审仍有 {n} 个阻塞项，已达自动修订上限，请人工处理或管理员强制定稿",
        f"已达自动修订上限（最多 {PLAN_REVIEW_MAX_ROUNDS} 轮自动修订），"
        "已停止自动派发下一轮修订；请人工处理阻塞项后重新定稿，或由管理员强制定稿。",
    )
    await db.commit()