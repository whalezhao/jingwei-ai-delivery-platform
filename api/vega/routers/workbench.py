"""工作台：需求 → 任务 → MR/CI/合并 全链路快照（流程图数据源，前端 5s 轮询）。

页面只显示实时工作的需求：所有任务都到终态（合并 / 失败 / MR 关闭）就退场，
不再提供已毕业名册——全部合入的需求状态会被置为 online（已上线），在需求池里查。"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import current_person
from ..bug_feedback import iteration_branch
from ..db import get_db
from ..jobs import MR_CLOSED_MARK
from ..models import (
    DeployEvent,
    DevGroup,
    DevTask,
    DevTaskEvent,
    GroupMember,
    MrReview,
    Person,
    PlanMessage,
    PlanReview,
    PlanVersion,
    RunnerTask,
    System,
    SystemOwner,
    Requirement,
    RequirementDoc,
    RequirementSystem,
)
from ..plan_scope import UNKNOWN, parse_plan_scope
from .requirements import _can_open
from .tasks import _runner_names

router = APIRouter(prefix="/api/workbench", tags=["workbench"])


def _iso(dt: datetime | None) -> str | None:
    """SQLite 读回的是不带时区的 UTC；补上 UTC 后前端才能按浏览器时区显示。"""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def task_outcome(t: DevTask, m: MrReview | None) -> str | None:
    """单任务终态：merged / failed / closed；None=还在流水线上。"""
    if t.status == "failed":
        return "failed"
    if t.status == "done":
        if (t.error or "").startswith(MR_CLOSED_MARK):
            return "closed"
        return "merged"
    return None


def requirement_graduation(outcomes: list[str | None]) -> str | None:
    """全部任务终态 → 需求收尾（不再上流程图）；全 merged=done，有 failed=failed，否则 closed。"""
    if not outcomes or any(o is None for o in outcomes):
        return None
    if all(o == "merged" for o in outcomes):
        return "done"
    if "failed" in outcomes:
        return "failed"
    return "closed"


@router.get("")
async def workbench(
    group_id: int | None = None,
    system_id: int | None = None,
    db: AsyncSession = Depends(get_db),
    _me: Person = Depends(current_person),
) -> dict:
    # 登录人所在研发组（多组取默认序第一个）→ 前端首进页面的默认筛选
    default_group_id = await db.scalar(
        select(GroupMember.group_id)
        .join(DevGroup, GroupMember.group_id == DevGroup.id)
        .where(GroupMember.person_id == _me.id)
        .order_by(DevGroup.id)
    )

    proj_q = select(System.id)
    if group_id:
        proj_q = proj_q.where(System.group_id == group_id)
    if system_id:
        proj_q = proj_q.where(System.id == system_id)
    pids = list((await db.scalars(proj_q)).all())
    if not pids:
        return {"requirements": [], "default_group_id": default_group_id}

    # 跟踪初态是「需求定稿」；Bug 没有需求文档，建单即进入跟踪
    final_req_ids = select(RequirementDoc.requirement_id).where(RequirementDoc.is_final.is_(True))
    linked_req_ids = select(RequirementSystem.requirement_id).where(
        RequirementSystem.system_id.in_(pids)
    )
    reqs = (
        await db.scalars(
            select(Requirement)
            .where(
                or_(Requirement.system_id.in_(pids), Requirement.id.in_(linked_req_ids)),
                or_(Requirement.id.in_(final_req_ids), Requirement.req_type == "bug"),
            )
            .order_by(Requirement.id.desc())
            .limit(50)
        )
    ).all()
    # Bug 反馈轮次的父需求可能已上线毕业退场：把仍在流程中的 Bug 子需求祖先保留下来，
    # 前端才能从父需求的 deploy 节点拉线到子需求的 plan 节点。
    ancestor_ids: set[int] = set()
    if reqs:
        maybe_tasks = (
            await db.scalars(
                select(DevTask)
                .where(DevTask.requirement_id.in_([r.id for r in reqs]))
                .order_by(DevTask.id)
            )
        ).all()
        maybe_by_req: dict[int, list[DevTask]] = {}
        for t in maybe_tasks:
            maybe_by_req.setdefault(t.requirement_id, []).append(t)
        req_by_id = {r.id: r for r in reqs}
        active = [
            r
            for r in reqs
            if requirement_graduation(
                [task_outcome(t, None) for t in maybe_by_req.get(r.id, [])]
            )
            is None
        ]
        for r in active:
            pid, guard = r.parent_requirement_id, 0
            while pid and guard < 50:
                guard += 1
                if pid not in req_by_id:
                    parent = await db.get(Requirement, pid)
                    if not parent:
                        break
                    req_by_id[pid] = parent
                ancestor_ids.add(pid)
                pid = req_by_id[pid].parent_requirement_id
        keep_ids = {r.id for r in active} | ancestor_ids
        reqs = sorted(
            (r for rid, r in req_by_id.items() if rid in keep_ids),
            key=lambda r: r.id,
            reverse=True,
        )
    # 需求关联的全部仓库：主仓 + RequirementSystem 关联仓（按主仓、关联录入顺序去重）
    rel_systems: dict[int, list[int]] = {}
    if reqs:
        rel_rows = (
            await db.execute(
                select(RequirementSystem.requirement_id, RequirementSystem.system_id)
                .where(RequirementSystem.requirement_id.in_([r.id for r in reqs]))
                .order_by(RequirementSystem.id)
            )
        ).all()
        for rid, sid in rel_rows:
            rel_systems.setdefault(rid, []).append(sid)
    all_system_ids = {r.system_id for r in reqs} | {
        sid for sids in rel_systems.values() for sid in sids
    }
    projects = {
        p.id: p
        for p in (await db.scalars(select(System).where(System.id.in_(all_system_ids)))).all()
    }
    group_ids = {p.group_id for p in projects.values()}
    groups = {g.id: g for g in (await db.scalars(select(DevGroup).where(DevGroup.id.in_(group_ids)))).all()}
    claimant_ids = {r.claimant_id for r in reqs if r.claimant_id}
    claimants = {
        p.id: p.name
        for p in (await db.scalars(select(Person).where(Person.id.in_(claimant_ids)))).all()
    } if claimant_ids else {}

    # 项目负责人（octo 通知对象）：前端「通知项目负责人」卡片直接展示名单
    owners: dict[int, list[str]] = {}
    if projects:
        rows = (
            await db.execute(
                select(SystemOwner.system_id, Person.name)
                .join(Person, SystemOwner.person_id == Person.id)
                .where(SystemOwner.system_id.in_(list(projects)))
                .order_by(SystemOwner.id)
            )
        ).all()
        for pid, name in rows:
            owners.setdefault(pid, []).append(name)

    # 定稿文档版本 + 定稿方案版本 + 定稿时间：阶段卡片的必要信息（不读 content 大字段）
    docs: dict[int, dict] = {}
    plan_versions: dict[int, dict] = {}
    egm_reqs: set[int] = set()
    if reqs:
        rid_list = [r.id for r in reqs]
        rows = (
            await db.execute(
                select(
                    RequirementDoc.requirement_id,
                    RequirementDoc.version,
                    RequirementDoc.filename,
                    RequirementDoc.created_at,
                )
                .where(RequirementDoc.requirement_id.in_(rid_list), RequirementDoc.is_final.is_(True))
                .order_by(RequirementDoc.id)
            )
        ).all()
        for rid, version, filename, created in rows:
            docs[rid] = {"version": version, "filename": filename, "time": _iso(created)}
        rows = (
            await db.execute(
                select(PlanVersion.requirement_id, PlanVersion.version, PlanVersion.created_at)
                .where(PlanVersion.requirement_id.in_(rid_list), PlanVersion.is_final.is_(True))
                .order_by(PlanVersion.id)
            )
        ).all()
        for rid, version, created in rows:
            plan_versions[rid] = {"version": version, "time": _iso(created)}
        rows = (
            await db.execute(
                select(PlanMessage.requirement_id)
                .where(
                    PlanMessage.requirement_id.in_(rid_list),
                    PlanMessage.mode == "plan",
                    PlanMessage.egm.is_(True),
                )
                .distinct()
            )
        ).scalars().all()
        egm_reqs = set(rows)

    # 方案轻量评审里程碑：每个需求按 id desc 最多取最近 3 条；批量补任务 mode 与方案版本号，避免 N+1
    plan_reviews: dict[int, list[dict]] = {}
    if reqs:
        rid_list = [r.id for r in reqs]
        review_rows = (
            await db.scalars(
                select(PlanReview)
                .where(PlanReview.requirement_id.in_(rid_list))
                .order_by(PlanReview.id.desc())
            )
        ).all()
        picked_reviews: dict[int, list[PlanReview]] = {}
        for review in review_rows:
            bucket = picked_reviews.setdefault(review.requirement_id, [])
            if len(bucket) < 3:
                bucket.append(review)
        runner_ids = {
            review.runner_task_id
            for bucket in picked_reviews.values()
            for review in bucket
            if review.runner_task_id
        }
        plan_version_ids = {
            review.plan_version_id
            for bucket in picked_reviews.values()
            for review in bucket
            if review.plan_version_id
        }
        review_modes: dict[int, str] = {}
        if runner_ids:
            mode_rows = (
                await db.execute(
                    select(RunnerTask.id, RunnerTask.payload).where(RunnerTask.id.in_(runner_ids))
                )
            ).all()
            for task_id, payload in mode_rows:
                review_modes[task_id] = (payload or {}).get("review_mode") or "light"
        plan_version_numbers: dict[int, int] = {}
        if plan_version_ids:
            version_rows = (
                await db.execute(
                    select(PlanVersion.id, PlanVersion.version).where(
                        PlanVersion.id.in_(plan_version_ids)
                    )
                )
            ).all()
            for version_id, version_number in version_rows:
                plan_version_numbers[version_id] = version_number
        for rid, bucket in picked_reviews.items():
            plan_reviews[rid] = [
                {
                    "id": review.id,
                    "plan_version_id": review.plan_version_id,
                    "version": (
                        plan_version_numbers.get(review.plan_version_id)
                        if review.plan_version_id
                        else None
                    ),
                    "status": review.status,
                    "blockers": review.blocker_count,
                    "mode": (
                        review_modes.get(review.runner_task_id, "light")
                        if review.runner_task_id
                        else "light"
                    ),
                    "created_at": _iso(review.created_at),
                }
                for review in bucket
            ]

    tasks = (
        await db.scalars(
            select(DevTask)
            .where(DevTask.requirement_id.in_([r.id for r in reqs]))
            .order_by(DevTask.id)
        )
    ).all()
    # 多仓任务可能落在关联仓：补齐任务归属系统，MR 才能按 (任务仓, iid) 对上评审记录
    extra_system_ids = {t.system_id for t in tasks if t.system_id} - set(projects)
    if extra_system_ids:
        projects.update(
            {
                p.id: p
                for p in (
                    await db.scalars(select(System).where(System.id.in_(extra_system_ids)))
                ).all()
            }
        )
    by_req: dict[int, list[DevTask]] = {}
    for t in tasks:
        by_req.setdefault(t.requirement_id, []).append(t)
    runners = await _runner_names(db, [t.id for t in tasks])

    # 专家归属：两条讨论各取最后一条用户消息的显式选择；未选就是没有，
    # 不回退项目/成员默认（与 requirements.post_plan_message 口径一致）。
    latest_pick: dict[tuple[int, str], str | None] = {}
    if reqs:
        rows = (
            await db.execute(
                select(PlanMessage.requirement_id, PlanMessage.mode, PlanMessage.agent_id)
                .where(
                    PlanMessage.requirement_id.in_([r.id for r in reqs]),
                    PlanMessage.role == "user",
                    PlanMessage.mode.in_(("requirement", "plan")),
                )
                .order_by(PlanMessage.id)
            )
        ).all()
        for rid, mode, aid in rows:
            latest_pick[(rid, mode)] = aid

    agent_name: dict[tuple[int, str], str] = {}  # (组, agent) → 人名
    agent_name_any: dict[str, str] = {}
    if group_ids:
        rows = (
            await db.execute(
                select(GroupMember.group_id, GroupMember.am_agent_id, Person.name)
                .join(Person, GroupMember.person_id == Person.id)
                .where(GroupMember.group_id.in_(group_ids))
            )
        ).all()
        for gid, aid, name in rows:
            if aid:
                agent_name[(gid, aid)] = name
                agent_name_any.setdefault(aid, name)

    def expert(r: Requirement, p: System, mode: str) -> dict | None:
        if (r.id, mode) not in latest_pick:
            return None  # 该模式还没聊过，不硬凑专家
        aid = latest_pick[(r.id, mode)]
        if not aid:
            return None  # 未显式选择专家 → 不显示归属
        return {"id": aid, "name": agent_name.get((p.group_id, aid)) or agent_name_any.get(aid) or aid}


    # 多 agent 协作统计：活跃任务的事件里按 parent 分泳道 → 子 agent 个数（去重）/ 事件数
    live_ids = [t.id for t in tasks if t.status in ("queued", "running", "pushed")]
    agents: dict[int, dict] = {}
    if live_ids:
        rows = (
            await db.execute(
                select(DevTaskEvent.dev_task_id, DevTaskEvent.payload).where(DevTaskEvent.dev_task_id.in_(live_ids))
            )
        ).all()
        subs: dict[int, set[str]] = {}
        for tid, payload in rows:
            a = agents.setdefault(tid, {"sub": 0, "events": 0})
            a["events"] += 1
            parent = (payload or {}).get("parent")
            if parent:
                subs.setdefault(tid, set()).add(parent)
        for tid, ids in subs.items():
            agents[tid]["sub"] = len(ids)

    # MR 初审/放行：取每个 (project, iid) 最新一条（同 MR 多 sha 重推时旧结论作废）
    mr_keys = {
        (t.system_id or r.system_id, t.mr_iid)
        for r in reqs
        for t in by_req.get(r.id, [])
        if t.mr_iid
    }
    mrs: dict[tuple[int, int], MrReview] = {}
    if mr_keys:
        rows = (
            await db.scalars(
                select(MrReview)
                .where(tuple_(MrReview.system_id, MrReview.mr_iid).in_(mr_keys))
                .order_by(MrReview.id)
            )
        ).all()
        for m in rows:
            mrs[(m.system_id, m.mr_iid)] = m

    # 部署触发测试：按需求作用域取部署事件（不能拿系统最近一次部署污染同系统其它需求）
    deploy_systems = {p.id for p in projects.values() if p.deploy_env_map}
    deploys: dict[int, list[DeployEvent]] = {}
    if deploy_systems:
        rows = (
            await db.scalars(
                select(DeployEvent)
                .where(
                    DeployEvent.system_id.in_(deploy_systems),
                    DeployEvent.status == "success",
                )
                .order_by(DeployEvent.deployed_at.desc())
            )
        ).all()
        for ev in rows:
            deploys.setdefault(ev.system_id, []).append(ev)

    def requirement_deploys(
        r: Requirement, r_tasks: list[DevTask], r_outcomes: list[str | None]
    ) -> dict[int, DeployEvent]:
        """本需求每个关联仓的部署事件：需求已上线，且部署发生在该仓最后一次合入之后。

        各仓合入时间可能错开：按任务归属取该仓自己的最后合入时间，避免先合入仓的部署被后合入仓拖掉；
        该仓没有合并任务时回退到全需求最后合入时间。"""
        if r.status != "online":
            return {}
        merged_by_system: dict[int, datetime] = {}
        for t, outcome in zip(r_tasks, r_outcomes):
            if outcome != "merged":
                continue
            merged_at = t.merged_at or t.updated_at
            sid = t.system_id or r.system_id
            if sid not in merged_by_system or merged_at > merged_by_system[sid]:
                merged_by_system[sid] = merged_at
        if not merged_by_system:
            return {}
        fallback_merge = max(merged_by_system.values())
        systems = (
            {r.system_id}
            | set(rel_systems.get(r.id, []))
            | {t.system_id for t in r_tasks if t.system_id}
        )
        found: dict[int, DeployEvent] = {}
        for sid in systems:
            last_merge = merged_by_system.get(sid, fallback_merge)
            for ev in deploys.get(sid, []):
                if ev.deployed_at < last_merge:
                    break  # 每个系统按部署时间倒序，后面只会更早
                found[sid] = ev
                break
        return found

    out = []
    for r in reqs:
        p = projects[r.system_id]
        group = groups[p.group_id]
        req_open = _can_open(r, _me)
        task_items = []
        outcomes = []
        r_tasks = by_req.get(r.id, [])
        for t in r_tasks:
            tp_id = t.system_id or r.system_id
            tp = projects.get(tp_id) or p
            m = mrs.get((tp_id, t.mr_iid)) if t.mr_iid else None
            outcome = task_outcome(t, m)
            outcomes.append(outcome)
            task_items.append(
                {
                    "id": t.id,
                    "code": t.code,
                    "title": t.title,
                    "status": t.status,
                    "system_id": tp_id,
                    "system_name": tp.name,
                    # 0 = 首轮，>0 = 返工后的任务；前端据此把两轮画成两段
                    "rework_round": t.rework_round,
                    # 详情页含需求文档/方案正文：与需求池同一可见性，前端据此禁用入口
                    "can_open": req_open,
                    "branch": t.branch,
                    "runner_name": runners.get(t.id),
                    "mr_iid": t.mr_iid,
                    "mr_url": t.mr_url,
                    "error": t.error,
                    "outcome": outcome,
                    "agents": agents.get(t.id),
                    "created_at": _iso(t.created_at),
                    "updated_at": _iso(t.updated_at),
                    "mr": {
                        "verdict": m.verdict,
                        "gate": m.gate,
                        "pipeline_url": m.pipeline_url,
                        "flow_state": m.flow_state,
                        "target_branch": m.target_branch
                        or iteration_branch(r, tp_id)
                        or tp.mr_target_branch,
                        "summary": m.summary,
                        "issues": len(m.issues or []),
                        "error": m.error,
                        "created_at": _iso(m.created_at),
                        "updated_at": _iso(m.updated_at),
                    } if m else None,
                }
            )
        if requirement_graduation(outcomes) and r.id not in ancestor_ids:
            continue  # 已收尾的需求退场，页面只留实时工作的（Bug 反馈的父需求例外）
        deps_by_system = requirement_deploys(r, r_tasks, outcomes)
        dep = max(deps_by_system.values(), key=lambda ev: ev.deployed_at, default=None)
        ordered_system_ids: list[int] = []
        for sid in [
            r.system_id,
            *rel_systems.get(r.id, []),
            *[t.system_id for t in r_tasks if t.system_id],
        ]:
            if sid not in ordered_system_ids and sid in projects:
                ordered_system_ids.append(sid)
        # 方案定稿时无改动的仓不建任务；前端据此隐藏占位子行
        scope = parse_plan_scope(
            r.plan_md, [projects[sid] for sid in ordered_system_ids]
        )
        systems_out = []
        for sid in ordered_system_ids:
            sp = projects[sid]
            sdep = deps_by_system.get(sid)
            systems_out.append(
                {
                    "id": sp.id,
                    "name": sp.name,
                    "path": sp.path,
                    "role": "primary" if sp.id == r.system_id else "related",
                    "scope": scope.statuses.get(sp.id, UNKNOWN),
                    "review_on": bool(sp.audit_prefixes),
                    "merge_on": bool(sp.auto_approve_prefixes),
                    "deploy_on": bool(sp.deploy_env_map),
                    "owners": owners.get(sp.id, []),
                    "deploy": (
                        {
                            "environment": sdep.environment,
                            "sha": sdep.sha,
                            "at": _iso(sdep.deployed_at),
                        }
                        if sdep
                        else None
                    ),
                }
            )
        out.append(
            {
                "id": r.id,
                "code": r.code,
                "title": r.title,
                "req_type": r.req_type,
                "status": r.status,
                "parent_requirement_id": r.parent_requirement_id,
                "bug_round": r.bug_round or 0,
                "iteration_branches": r.iteration_branches or {},
                "can_open": req_open,
                "claimant_name": claimants.get(r.claimant_id),
                "created_at": _iso(r.created_at),
                "system_id": p.id,
                "system_name": p.name,
                "systems": systems_out,
                "group_id": p.group_id,
                "doc_final": True,  # 只有定稿需求才会走到这里（跟踪初态）
                "plan_final": r.status in ("confirmed", "archived", "online"),  # 方案定稿节点
                "doc": docs.get(r.id),  # 定稿文档版本/文件名/定稿时间（需求定稿卡片的核心信息）
                "plan": plan_versions.get(r.id),  # 定稿方案版本号 + 定稿时间
                "plan_egm": r.id in egm_reqs,  # 方案讨论中用过 EGM 设计技能
                "plan_reviews": plan_reviews.get(r.id, []),  # 最近方案评审（最多 3 条，id desc）
                # 轨道按项目配置裁剪：没配就没有这两段，终点改为 octo 通知负责人
                "review_on": bool(p.audit_prefixes),
                "merge_on": bool(p.auto_approve_prefixes),
                "owners": owners.get(p.id, []),
                "doc_agent": expert(r, p, "requirement"),  # 协助写需求的专家
                "plan_agent": expert(r, p, "plan"),  # 共同编写方案的专家
                # 部署/测试泳道：系统配了映射才画；deploy 是命中本需求作用域的部署事件
                "deploy_on": bool(p.deploy_env_map),
                # 方案返工回路：只要有返工轮次就输出（复审通过后 state 为空，返工仍进入开发/完成展示）
                "rework": (
                    {"round": r.rework_round, "state": r.rework_state}
                    if (r.rework_round or 0) > 0
                    else None
                ),
                "deploy": (
                    {
                        "environment": dep.environment,
                        "sha": dep.sha,
                        "at": _iso(dep.deployed_at),
                    }
                    if dep
                    else None
                ),
                "tasks": task_items,
            }
        )
    return {"requirements": out, "default_group_id": default_group_id}
