"""部署后自动触发需求测试：事件匹配、调用 QA 内部接口、汇总通知。

匹配口径（item 312 后的多系统与无测试任务语义）：
- 处理系统内「全部任务已合入、尚未终态」的需求（status=confirmed/online，且至少一个任务属于本系统）
- 多系统需求必须等所有涉及系统都在各自最后合入之后部署成功，未齐前不触发也不误判
- 同一环境、合入之后已有部署触发的批次 → 跳过
- QA 返回 no_cases 且该需求没有任何 QA 测试任务 → 通知涉及系统的测试负责人并置终态（幂等）
- 其余逐个调 QA 发起，返回的 4xx 记成跳过原因，5xx/连不上记成错误
"""

from __future__ import annotations

import logging
from datetime import datetime

import httpx
from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .config import get_settings
from .models import (
    DeployEvent,
    DevGroup,
    DevTask,
    GitlabEvent,
    NotifyLog,
    Requirement,
    RequirementSystem,
    System,
    utcnow,
)
from .notify import merge_mentions, notify, project_owners, qa_owners
from .terminal import (
    NO_QA_TASK_REASON,
    as_utc,
    deploy_facts,
    involved_systems,
    mark_requirement_terminal,
    merged_by_system,
    no_qa_task_noticed,
    task_state,
)

log = logging.getLogger(__name__)

# 跳过原因 → 汇总消息里的短标签
VIRTUAL_ENVIRONMENT = "virtual"
# QA 默认环境（qa/app/environments.py DEFAULT_ENVIRONMENT）；映射不到时虚拟部署落到这里
DEFAULT_QA_ENV = "默认"

SKIP_LABEL = {
    "no_cases": "无用例",
    "running": "进行中",
    "already_tested": "已测过",
    "merged_after_deploy": "部署后合入",
    "deploy_pending": "待部署",
    "deploy_running": "部署中",
    "no_test_task": "无测试任务",
    "no_model": "模型未配",
    "quota": "额度不足",
    "qa_rejected": "QA 拒绝",
}


async def create_virtual_deploy(
    db: AsyncSession,
    task: DevTask,
    system: System,
    *,
    merged_at: datetime,
    merge_sha: str | None = None,
) -> int | None:
    """系统不支持自动部署时，MR 合并后生成虚拟部署事件（幂等），返回事件 id。

    deployed_at 取合并时间（= task.merged_at），满足终态门槛 deployed_at >= merge_at；
    环境名固定 virtual 且 is_virtual=True，避免与真实部署事件混淆。
    """
    if system.auto_deploy is not False:
        return None
    sha = (merge_sha or "").strip() or f"virtual-{task.id}"
    existing = await db.scalar(
        select(DeployEvent.id).where(
            DeployEvent.system_id == system.id,
            DeployEvent.environment == VIRTUAL_ENVIRONMENT,
            DeployEvent.sha == sha,
        )
    )
    if existing is not None:
        return existing
    ev = DeployEvent(
        system_id=system.id,
        gitlab_project_id=system.gitlab_project_id,
        environment=VIRTUAL_ENVIRONMENT,
        ref=system.mr_target_branch or None,
        sha=sha,
        status="success",
        deployed_at=merged_at,
        payload={"virtual": True, "task_id": task.id},
        is_virtual=True,
    )
    db.add(ev)
    await db.flush()
    return ev.id


async def _merge_sha_from_events(
    db: AsyncSession, system: System, task: DevTask
) -> str | None:
    """历史任务没存 merge_commit_sha：从 webhook 留存的 Merge Request Hook 里找回真实 sha。"""
    if not task.mr_iid or task.merged_at is None:
        return None
    rows = (
        await db.scalars(
            select(GitlabEvent.payload)
            .where(
                GitlabEvent.group_id == system.group_id,
                GitlabEvent.event_type == "Merge Request Hook",
            )
            .order_by(GitlabEvent.id.desc())
            .limit(100)
        )
    ).all()
    for payload in rows:
        attrs = payload.get("object_attributes") if isinstance(payload, dict) else None
        proj = payload.get("project") if isinstance(payload, dict) else None
        if not isinstance(attrs, dict) or not isinstance(proj, dict):
            continue
        if str(attrs.get("iid")) != str(task.mr_iid):
            continue
        if proj.get("id") != system.gitlab_project_id:
            continue
        sha = attrs.get("merge_commit_sha") or attrs.get("squash_commit_sha")
        if sha:
            return str(sha)
    return None


async def backfill_virtual_deploys(
    db: AsyncSession, *, system_ids: set[int] | None = None
) -> dict:
    """给 auto_deploy=False 系统补建历史已合入任务的虚拟部署（幂等）。

    覆盖开关生效/上线之前就合并的任务：逐条建事件、提交后交 handle_deploy_event
    触发测试 / 无测试终态；多仓未齐由 deployment_blockers 拦截，后续事件补齐再触发。
    """
    stmt = (
        select(DevTask, System)
        .join(Requirement, Requirement.id == DevTask.requirement_id)
        .join(System, System.id == func.coalesce(DevTask.system_id, Requirement.system_id))
        .where(
            DevTask.status == "done",
            DevTask.merged_at.is_not(None),
            System.auto_deploy.is_(False),
        )
        .order_by(DevTask.id)
    )
    if system_ids is not None:
        if not system_ids:
            return {"created": 0, "handled": 0}
        stmt = stmt.where(System.id.in_(system_ids))
    candidates = [
        (task.id, system.id)
        for task, system in (await db.execute(stmt)).all()
        if task_state(task) == "merged"
    ]
    if not candidates:
        return {"created": 0, "handled": 0}
    existing = (
        await db.scalars(
            select(DeployEvent).where(
                DeployEvent.system_id.in_({sid for _, sid in candidates}),
                DeployEvent.environment == VIRTUAL_ENVIRONMENT,
            )
        )
    ).all()
    covered_tasks = {
        ev.payload.get("task_id")
        for ev in existing
        if isinstance(ev.payload, dict) and ev.payload.get("task_id") is not None
    }
    covered_sha = {(ev.system_id, ev.sha) for ev in existing}
    created = handled = 0
    for task_id, system_id in candidates:
        if task_id in covered_tasks:
            continue
        task = await db.get(DevTask, task_id)
        system = await db.get(System, system_id)
        if task is None or system is None:
            continue
        merge_sha = await _merge_sha_from_events(db, system, task)
        if (system_id, merge_sha or f"virtual-{task_id}") in covered_sha:
            continue
        event_id = await create_virtual_deploy(
            db, task, system, merged_at=task.merged_at, merge_sha=merge_sha
        )
        if event_id is None:
            continue
        covered_tasks.add(task_id)
        covered_sha.add((system_id, merge_sha or f"virtual-{task_id}"))
        created += 1
        await db.commit()
        try:
            await handle_deploy_event(db, event_id)
            handled += 1
        except Exception:  # noqa: BLE001 处理失败留待 deploy_poll 重试
            await db.rollback()
            log.exception("backfill virtual deploy handling failed: event=%s", event_id)
    return {"created": created, "handled": handled}


async def last_merge_at(db: AsyncSession, requirement_id: int) -> datetime | None:
    """该需求全部任务的最后合入时间；旧数据 merged_at 为空时用 updated_at 兜底。"""
    ts = await db.scalar(
        select(func.max(DevTask.merged_at)).where(DevTask.requirement_id == requirement_id)
    )
    if ts is not None:
        return ts
    return await db.scalar(
        select(func.max(DevTask.updated_at)).where(DevTask.requirement_id == requirement_id)
    )


async def already_tested(
    db: AsyncSession, requirement_id: int, environment: str, since: datetime
) -> bool:
    """该需求在同一环境、since 之后是否已有部署触发的批次。

    QA 表与 vega 同库，但只读、不建 ORM 映射（create_all 会和 QA 迁移抢建表）。
    shortcut: SQLite 测试库没有 qa_* 表，查不到按“没测过”处理。
    """
    try:
        row = await db.execute(
            text(
                "SELECT 1 FROM qa_run_batches b JOIN qa_test_tasks t ON t.id = b.task_id "
                "WHERE t.requirement_id = :rid AND b.trigger = 'deployment' "
                "AND b.environment_name = :env AND b.created_at >= :since LIMIT 1"
            ),
            {"rid": requirement_id, "env": environment, "since": since},
        )
        return row.first() is not None
    except Exception:  # noqa: BLE001 测试库/表缺失
        return False


async def has_qa_test_task(db: AsyncSession, requirement_id: int) -> bool:
    """该需求是否已经存在 QA 测试任务（含人工/历史创建）。

    qa_test_tasks 只有在真正发起过一次需求测试后才会建行；部署前没有行是正常状态，
    因此「没有测试任务」的最终判定仍以 QA 内部接口返回 no_cases 为准，这里只用于
    防止已有任务的需求被误判进无任务分支。
    """
    try:
        row = await db.execute(
            text("SELECT 1 FROM qa_test_tasks WHERE requirement_id = :rid LIMIT 1"),
            {"rid": requirement_id},
        )
        return row.first() is not None
    except Exception:  # noqa: BLE001 测试库/表缺失
        return False


def _skip_reason(detail: str) -> str:
    if "用例" in detail or "功能" in detail:
        return "no_cases"
    if "进行中" in detail:
        return "running"
    if "模型" in detail:
        return "no_model"
    if "额度" in detail:
        return "quota"
    return "qa_rejected"


async def call_qa_run(requirement_id: int, environment: str, deploy_event_id: int) -> tuple[str, str | None]:
    """调 QA 内部接口发起测试。返回 (ok|skip|error, 原因)。"""
    s = get_settings()
    url = f"{s.qa_base_url.rstrip('/')}/internal/requirements/{requirement_id}/run"
    try:
        async with httpx.AsyncClient(timeout=30.0, trust_env=False) as client:
            r = await client.post(
                url,
                json={"environment_name": environment, "deploy_event_id": deploy_event_id},
                headers={"X-Vega-Service": s.qa_service_token},
            )
    except httpx.HTTPError as e:
        return "error", f"QA 不可达：{e}"
    if r.status_code == 201:
        return "ok", None
    detail = ""
    try:
        detail = str((r.json() or {}).get("detail") or "")
    except ValueError:
        pass
    if r.status_code == 409:
        return "skip", "already_tested" if "已发起" in detail else "running"
    if r.status_code == 400:
        return "skip", _skip_reason(detail)
    return "error", f"QA {r.status_code} {detail[:80]}"


async def _done(db: AsyncSession, ev: DeployEvent, result: dict) -> dict:
    ev.result = result
    ev.handled_at = utcnow()
    await db.commit()
    return result


async def _notify_summary(
    db: AsyncSession, group: DevGroup, system: System, ev: DeployEvent, result: dict
) -> None:
    triggered: list[str] = result["triggered"]
    skipped: dict[str, list[str]] = result["skipped"]
    bits = "、".join(triggered[:8]) + ("…" if len(triggered) > 8 else "")
    skip_text = "，".join(
        f"{SKIP_LABEL.get(k, k)} {len(v)}"
        for k, v in skipped.items()
        if k in ("no_cases", "running")
    )
    label = "虚拟部署" if ev.is_virtual else f"{ev.environment} 部署"
    lines = [
        f"🚀 {label}（{ev.sha[:8]}）已触发 {len(triggered)} 个需求测试",
        f"需求：{bits}",
    ]
    if skip_text:
        lines.append(f"跳过：{skip_text}")
    people = merge_mentions(*(await qa_owners(db, system.id)), *(await project_owners(db, system.id)))
    await notify(db, group, "\n".join(lines), reason="deploy_autotest", mention=people)


async def _notify_error(
    db: AsyncSession, group: DevGroup, system: System, ev: DeployEvent, errors: list[str]
) -> None:
    people = merge_mentions(*(await qa_owners(db, system.id)), *(await project_owners(db, system.id)))
    await notify(
        db,
        group,
        f"⚠️ {'虚拟部署' if ev.is_virtual else f'{ev.environment} 部署'}（{ev.sha[:8]}）"
        "触发的测试未成功发起：\n" + "\n".join(errors),
        reason="deploy_autotest_failed",
        mention=people,
    )


async def deployment_blockers(
    db: AsyncSession, req: Requirement, tasks: list[DevTask]
) -> list[str]:
    """多系统需求尚未满足部署条件的阻塞原因（空 = 所有涉及系统都已按各自最后合入部署）。"""
    involved = involved_systems(req, tasks)
    if not involved:
        return ["deploy_pending"]
    merged = merged_by_system(req, tasks)
    fallback = max(merged.values()) if merged else None
    active, last_deploy = await deploy_facts(db, involved)
    blockers: list[str] = []
    if active & involved:
        blockers.append("deploy_running")
    for sid in sorted(involved):
        merge_at = as_utc(merged.get(sid, fallback))
        deployed_at = as_utc(last_deploy.get(sid))
        if deployed_at is None:
            blockers.append("deploy_pending")
        elif merge_at is None or deployed_at < merge_at:
            blockers.append("merged_after_deploy")
    return blockers


def _qa_env_for(system: System | None, environment: str) -> str | None:
    if not system:
        return None
    mapping = {
        m.get("gitlab"): m.get("qa")
        for m in (system.deploy_env_map or [])
        if m.get("gitlab") and m.get("qa")
    }
    return mapping.get(environment)


def _first_qa_env(system: System | None) -> str | None:
    if not system:
        return None
    for m in system.deploy_env_map or []:
        if m.get("gitlab") and m.get("qa"):
            return m["qa"]
    return None


async def _virtual_qa_env(
    db: AsyncSession, system_ids: set[int], prefer: System | None = None
) -> str:
    """虚拟部署没有 GitLab 环境可映射：优先本系统，其次同需求其它系统，最后 QA 默认环境。"""
    order: list[System | None] = [prefer] if prefer else []
    seen = {prefer.id} if prefer else set()
    for sid in sorted(system_ids):
        if sid not in seen:
            order.append(await db.get(System, sid))
            seen.add(sid)
    for s in order:
        qa = _first_qa_env(s)
        if qa:
            return qa
    return DEFAULT_QA_ENV


async def _requirement_group(
    db: AsyncSession, req: Requirement
) -> tuple[System | None, DevGroup | None]:
    system = await db.get(System, req.system_id)
    group = await db.get(DevGroup, system.group_id) if system else None
    return system, group


async def _notify_no_qa_task(db: AsyncSession, req: Requirement, tasks: list[DevTask]) -> None:
    """通知需求涉及系统的测试负责人：该需求没有对应的测试任务（幂等）。"""
    if await no_qa_task_noticed(db, req):
        return
    owner_systems = set(involved_systems(req, tasks))
    linked = await db.scalars(
        select(RequirementSystem.system_id).where(
            RequirementSystem.requirement_id == req.id
        )
    )
    owner_systems |= set(linked.all())
    people_pool = []
    for sid in sorted(owner_systems):
        people_pool.extend(await qa_owners(db, sid))
    people = merge_mentions(*people_pool)
    _system, group = await _requirement_group(db, req)
    if not group:
        return
    content = (
        f"⚠️ 该需求 {req.code}《{req.title}》没有对应的测试任务\n"
        "部署已完成，但 QA 中未创建该需求的测试任务；需求进入终态（online），请测试负责人确认。"
    )
    await notify(db, group, content, reason=NO_QA_TASK_REASON, mention=people)
    # notify 可能被替身替换或外部通道失败；幂等标记必须落库，避免重复部署/轮询重复通知。
    if not await no_qa_task_noticed(db, req):
        db.add(
            NotifyLog(
                group_id=group.id,
                octo_chat=group.octo_group_no,
                mentioned_uids=[p.octo_uid for p in people if p and p.octo_uid],
                content=content,
                reason=NO_QA_TASK_REASON,
                ok=True,
            )
        )
        await db.commit()


async def _handle_no_qa_task(db: AsyncSession, req: Requirement, tasks: list[DevTask]) -> None:
    await _notify_no_qa_task(db, req, tasks)
    await mark_requirement_terminal(db, req.id)


async def process_ready_requirement(
    db: AsyncSession,
    req: Requirement,
    tasks: list[DevTask],
    *,
    qa_env: str,
    deploy_event_id: int,
) -> tuple[str, str | None]:
    """部署条件已满足的单个需求：触发 QA 或走无测试任务路径。

    返回 (outcome, reason)：ok=已触发；skip=跳过；error=调用失败。
    """
    has_task = await has_qa_test_task(db, req.id)
    if await no_qa_task_noticed(db, req):
        if not has_task:
            # 已按无测试任务通知过；补齐终态推进（幂等，不重复通知）
            await mark_requirement_terminal(db, req.id)
            return "skip", "no_test_task"
        # 后续补上了 QA 测试任务：不再重复通知，正常走触发/跳过流程
    merged_at = max(as_utc(t.merged_at or t.updated_at) for t in tasks)
    if await already_tested(db, req.id, qa_env, merged_at):
        return "skip", "already_tested"
    status, reason = await call_qa_run(req.id, qa_env, deploy_event_id)
    if status == "ok":
        return "ok", None
    if status == "skip":
        if reason == "no_cases" and not has_task:
            await _handle_no_qa_task(db, req, tasks)
            return "skip", "no_test_task"
        return "skip", reason or "qa_rejected"
    return "error", reason


async def handle_deploy_event(db: AsyncSession, event_id: int) -> dict:
    """匹配一次部署事件：触发待测需求，回填 result 并按矩阵推送通知。"""
    ev = await db.get(DeployEvent, event_id)
    if ev is None or ev.handled_at is not None:
        return {"skipped": "handled"}
    system = await db.get(System, ev.system_id)
    group = await db.get(DevGroup, system.group_id) if system else None
    if not system or not group:
        return await _done(db, ev, {"skipped": "system_missing"})

    virtual = bool(ev.is_virtual)
    qa_env = None if virtual else _qa_env_for(system, ev.environment)
    if not virtual and not qa_env:
        log.warning(
            "deploy event %s skipped: environment %r has no QA mapping (system=%s, deploy_env_map=%s)",
            ev.id,
            ev.environment,
            system.id,
            system.deploy_env_map,
        )
        return await _done(db, ev, {"skipped": "env_not_mapped"})

    triggered: list[str] = []
    skipped: dict[str, list[str]] = {}
    errors: list[str] = []
    # 部署的是哪个仓就要测「用到这个仓」的需求：主仓或关联仓命中都算
    reqs = (
        await db.scalars(
            select(Requirement).where(
                or_(
                    Requirement.system_id == system.id,
                    Requirement.id.in_(
                        select(RequirementSystem.requirement_id).where(
                            RequirementSystem.system_id == system.id
                        )
                    ),
                ),
                Requirement.status.in_(("confirmed", "online")),
            )
        )
    ).all()
    for req in reqs:
        # 只测「全部任务已合入、等待部署后测试」的需求；还有在跑/失败/关闭任务的不触发
        req_tasks = list(
            (await db.scalars(select(DevTask).where(DevTask.requirement_id == req.id))).all()
        )
        if not req_tasks or any(task_state(t) != "merged" for t in req_tasks):
            continue
        blockers = await deployment_blockers(db, req, req_tasks)
        if blockers:
            reason = (
                "merged_after_deploy"
                if "merged_after_deploy" in blockers
                else blockers[0]
            )
            skipped.setdefault(reason, []).append(req.code)
            continue
        req_qa_env = qa_env or await _virtual_qa_env(
            db, involved_systems(req, req_tasks), prefer=system
        )
        outcome, reason = await process_ready_requirement(
            db, req, req_tasks, qa_env=req_qa_env, deploy_event_id=ev.id
        )
        if outcome == "ok":
            triggered.append(req.code)
        elif outcome == "skip":
            skipped.setdefault(reason or "qa_rejected", []).append(req.code)
        else:
            errors.append(f"{req.code}：{reason}")

    result = {
        "environment": ev.environment,
        "qa_env": qa_env or await _virtual_qa_env(db, {system.id}, prefer=system),
        "triggered": triggered,
        "skipped": skipped,
        "errors": errors,
    }
    if triggered:
        await _notify_summary(db, group, system, ev, result)
    if errors:
        await _notify_error(db, group, system, ev, errors)
    if errors and not triggered and not skipped:
        # 全线失败（QA 挂了/密钥错）：不置 handled，留给 deploy_poll 重试
        ev.result = result
        await db.commit()
        return result
    return await _done(db, ev, result)


async def _latest_success_deploy(
    db: AsyncSession, system_ids: set[int]
) -> DeployEvent | None:
    if not system_ids:
        return None
    return await db.scalar(
        select(DeployEvent)
        .where(
            DeployEvent.system_id.in_(system_ids),
            DeployEvent.status == "success",
        )
        .order_by(DeployEvent.deployed_at.desc(), DeployEvent.id.desc())
        .limit(1)
    )


async def evaluate_requirement_deploy(
    db: AsyncSession, req: Requirement, tasks: list[DevTask] | None = None
) -> tuple[str, str | None]:
    """轮询兜底：重新评估单个需求的部署后处理（供 deploy_poll / poll_requirements 调用）。"""
    if tasks is None:
        tasks = list(
            (await db.scalars(select(DevTask).where(DevTask.requirement_id == req.id))).all()
        )
    if not tasks or any(task_state(t) != "merged" for t in tasks):
        return "skip", "not_merged"
    blockers = await deployment_blockers(db, req, tasks)
    if blockers:
        reason = "merged_after_deploy" if "merged_after_deploy" in blockers else blockers[0]
        return "skip", reason
    involved = involved_systems(req, tasks)
    ev = await _latest_success_deploy(db, involved)
    if ev is None:
        return "skip", "deploy_pending"
    system = await db.get(System, ev.system_id)
    if ev.is_virtual:
        qa_env = await _virtual_qa_env(db, involved, prefer=system)
    else:
        qa_env = _qa_env_for(system, ev.environment)
        if not qa_env:
            return "skip", "env_not_mapped"
    outcome, reason = await process_ready_requirement(
        db, req, tasks, qa_env=qa_env, deploy_event_id=ev.id
    )
    if outcome == "ok":
        req_system, group = await _requirement_group(db, req)
        if req_system and group:
            try:
                await _notify_summary(
                    db,
                    group,
                    req_system,
                    ev,
                    {
                        "environment": ev.environment,
                        "qa_env": qa_env,
                        "triggered": [req.code],
                        "skipped": {},
                    },
                )
            except Exception:  # noqa: BLE001 通知失败不影响触发结果
                log.exception("notify deploy summary failed for %s", req.code)
    return outcome, reason


def _deploy_deferred_keys(events: list[DeployEvent], code: str) -> set[str]:
    """该需求被已处理部署事件跳过的原因集合；已触发过的返回空集。"""
    keys: set[str] = set()
    for ev in events:
        result = ev.result if isinstance(ev.result, dict) else {}
        if code in (result.get("triggered") or []):
            return set()
        skipped = result.get("skipped")
        if isinstance(skipped, dict):
            for key in ("deploy_pending", "deploy_running", "merged_after_deploy", "no_cases"):
                if code in (skipped.get(key) or []):
                    keys.add(key)
    return keys


async def reevaluate_pending_deployments(
    db: AsyncSession, *, multi_system_only: bool = False
) -> dict:
    """重新评估曾被部署事件跳过、后续系统部署补齐后仍待处理的需求。"""
    reqs = list(
        (
            await db.scalars(
                select(Requirement).where(Requirement.status == "confirmed")
            )
        ).all()
    )
    stats = {"checked": 0, "triggered": 0, "no_test_task": 0, "skipped": 0}
    if not reqs:
        return stats
    ids = [r.id for r in reqs]
    tasks = list(
        (await db.scalars(select(DevTask).where(DevTask.requirement_id.in_(ids)))).all()
    )
    by_req: dict[int, list[DevTask]] = {}
    for t in tasks:
        by_req.setdefault(t.requirement_id, []).append(t)
    all_systems = {
        sid for r in reqs for sid in involved_systems(r, by_req.get(r.id, []))
    }
    handled_by_system: dict[int, list[DeployEvent]] = {}
    if all_systems:
        handled = list(
            (
                await db.scalars(
                    select(DeployEvent).where(
                        DeployEvent.system_id.in_(all_systems),
                        DeployEvent.handled_at.is_not(None),
                    )
                )
            ).all()
        )
        for ev in handled:
            handled_by_system.setdefault(ev.system_id, []).append(ev)
    for r in reqs:
        ts = by_req.get(r.id, [])
        if not ts or any(task_state(t) != "merged" for t in ts):
            continue
        involved = involved_systems(r, ts)
        if multi_system_only and len(involved) <= 1:
            continue
        events = [ev for sid in involved for ev in handled_by_system.get(sid, [])]
        deferred_keys = _deploy_deferred_keys(events, r.code)
        if not deferred_keys:
            continue
        # 已有 QA 测试任务且上次只是 no_cases（模块/功能配置问题）的，不每轮重复打 QA
        if deferred_keys <= {"no_cases"} and await has_qa_test_task(db, r.id):
            continue
        stats["checked"] += 1
        outcome, reason = await evaluate_requirement_deploy(db, r, ts)
        if outcome == "ok":
            stats["triggered"] += 1
        elif outcome == "skip" and reason == "no_test_task":
            stats["no_test_task"] += 1
        else:
            stats["skipped"] += 1
    return stats
