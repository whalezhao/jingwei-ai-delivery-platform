"""工作台：需求 → 任务 → MR/CI/合并 全链路快照（流程图数据源，前端 5s 轮询）。

页面只显示实时工作的需求：所有任务都到终态（合并 / 失败 / MR 关闭）就退场，
不再提供已毕业名册——全部合入的需求状态会被置为 online（已上线），在需求池里查。"""

from __future__ import annotations

import asyncio
import re
import weakref
from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import bindparam, case, func, or_, select, text, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from ..auth import current_person
from ..bug_feedback import iteration_branch
from ..db import get_db
from ..terminal import as_utc, task_state, terminal_ready_map
from ..models import (
    DeployEvent,
    DevGroup,
    DevTask,
    DevTaskEvent,
    GitlabEvent,
    GroupMember,
    MrReview,
    NotifyLog,
    Person,
    PlanMessage,
    PlanReview,
    PlanVersion,
    RunnerNode,
    RunnerTask,
    System,
    SystemOwner,
    Requirement,
    RequirementDoc,
    RequirementSystem,
)
from ..plan_scope import UNKNOWN, parse_plan_scope
from .requirements import _can_open

router = APIRouter(prefix="/api/workbench", tags=["workbench"])


def _iso(dt: datetime | str | None) -> str | None:
    """SQLite 读回的是不带时区的 UTC；补上 UTC 后前端才能按浏览器时区显示。"""
    if dt is None:
        return None
    if isinstance(dt, str):  # raw SQL 走 SQLite 测试库时拿回字符串
        try:
            dt = datetime.fromisoformat(dt.replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _webhook_time(value) -> datetime | None:
    """GitLab webhook 的时间字段可能是 RFC3339 字符串，也可能是 unix 时间戳。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return None


def _webhook_iso(value) -> str | None:
    return _iso(_webhook_time(value))


def _event_project_id(payload: dict) -> int | None:
    pid = payload.get("project_id") or (payload.get("project") or {}).get("id")
    try:
        return int(pid) if pid is not None else None
    except (TypeError, ValueError):
        return None


_GITLAB_EVENT_TYPES = ("Pipeline Hook", "Merge Request Hook")
_WORKBENCH_EVENT_WINDOW = 2000
_NOTIFY_LOG_WINDOW = 4000
_DEV_TASK_FIELDS = (
    DevTask.id,
    DevTask.requirement_id,
    DevTask.system_id,
    DevTask.code,
    DevTask.status,
    DevTask.am_agent_id,
    DevTask.title,
    DevTask.branch,
    DevTask.mr_iid,
    DevTask.mr_url,
    DevTask.error,
    DevTask.created_at,
    DevTask.updated_at,
    DevTask.merged_at,
    DevTask.rework_round,
)


def _compact_gitlab_event(event_type: str, payload) -> dict | None:
    """把 webhook payload 压成工作台需要的精简记录；畸形行返回 None（仍占窗口名额）。"""
    if not isinstance(payload, dict):
        return None
    gl_pid = _event_project_id(payload)
    attrs = payload.get("object_attributes") or {}
    if gl_pid is None or not isinstance(attrs, dict):
        return None
    if event_type == "Pipeline Hook":
        failed_jobs = []
        for job in payload.get("builds") or []:
            if (
                isinstance(job, dict)
                and job.get("status") == "failed"
                and not job.get("allow_failure")
            ):
                failed_jobs.append({"name": job.get("name"), "stage": job.get("stage")})
        duration = attrs.get("duration")
        try:
            duration = float(duration) if duration is not None else None
        except (TypeError, ValueError):
            duration = None
        return {
            "kind": "pipeline",
            "project_id": gl_pid,
            "pipeline": {
                "id": attrs.get("id"),
                "sha": str(attrs.get("sha") or ""),
                "status": attrs.get("status"),
                "name": attrs.get("name"),
                "url": attrs.get("url") or attrs.get("web_url"),
                "duration": duration,
                "updated_at": _webhook_iso(attrs.get("updated_at") or attrs.get("finished_at")),
                "failed_jobs": failed_jobs,
            },
        }
    iid = attrs.get("iid")
    sha = attrs.get("merge_commit_sha") or attrs.get("squash_commit_sha")
    if iid is not None and sha:
        try:
            return {"kind": "merge", "project_id": gl_pid, "iid": int(iid), "sha": str(sha)}
        except (TypeError, ValueError):
            return None
    return None


# gitlab_event / notify_log 都是只追加的落库表；工作台每 5s 轮询，原实现每次都要
# 拉 2000 条大 payload + 4000 条通知全文反序列化（生产实测仅这两项就 ~2s）。
# 这里在进程内缓存按组划分的最近 N 行窗口：
#   1. 首次访问某组时拉该组最近 N 行建立窗口（含畸形行占位，保持 limit 语义一致）；
#   2. 之后每次请求只用 MAX(id) 探测新行，仅增量补拉新增行；
#   3. 多个组组合查询时在内存中合并取最新 N 行（每组各保留最近 N 行即可覆盖任意组合）。
_gl_cache_max_id: int | None = None
_gl_group_rows: dict[int, dict[int, dict | None]] = {}
_nl_cache_max_id: int | None = None
_nl_group_rows: dict[int, dict[int, tuple]] = {}
_workbench_cache_locks: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def _workbench_cache_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _workbench_cache_locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _workbench_cache_locks[loop] = lock
    return lock


def _trim_group_rows(bucket: dict, window: int) -> None:
    overflow = len(bucket) - window
    if overflow > 0:
        for row_id in sorted(bucket)[:overflow]:
            bucket.pop(row_id, None)


async def _workbench_cache_max_ids(db: AsyncSession) -> tuple[int, int]:
    """一次往返取两张只追加表的最新 id，供两个缓存共用（比分别 MAX/ORDER BY 少一次查询）。"""
    row = (
        await db.execute(
            select(
                select(GitlabEvent.id)
                .order_by(GitlabEvent.id.desc())
                .limit(1)
                .scalar_subquery(),
                select(NotifyLog.id)
                .order_by(NotifyLog.id.desc())
                .limit(1)
                .scalar_subquery(),
            )
        )
    ).first()
    return int((row[0] if row else None) or 0), int((row[1] if row else None) or 0)


async def _gitlab_event_records(
    db: AsyncSession, group_ids: set[int], cur_max: int | None = None
) -> list[dict]:
    """返回 group_ids 窗口内（最新 2000 行）的有效事件精简记录，按事件 id 倒序。"""
    global _gl_cache_max_id
    async with _workbench_cache_lock():
        if cur_max is None:
            cur_max = int(
                await db.scalar(
                    select(GitlabEvent.id).order_by(GitlabEvent.id.desc()).limit(1)
                )
                or 0
            )
        loaded = list(_gl_group_rows)
        if _gl_cache_max_id is None:
            _gl_cache_max_id = cur_max
        elif cur_max > _gl_cache_max_id and loaded:
            rows = (
                await db.execute(
                    select(
                        GitlabEvent.id,
                        GitlabEvent.group_id,
                        GitlabEvent.event_type,
                        GitlabEvent.payload,
                    )
                    .where(
                        GitlabEvent.id > _gl_cache_max_id,
                        GitlabEvent.id <= cur_max,
                        GitlabEvent.group_id.in_(loaded),
                        GitlabEvent.event_type.in_(_GITLAB_EVENT_TYPES),
                    )
                    .order_by(GitlabEvent.id)
                )
            ).all()
            touched: set[int] = set()
            for eid, gid, etype, payload in rows:
                bucket = _gl_group_rows.get(gid)
                if bucket is None:
                    continue
                bucket[eid] = _compact_gitlab_event(etype, payload)
                touched.add(gid)
            for gid in touched:
                _trim_group_rows(_gl_group_rows[gid], _WORKBENCH_EVENT_WINDOW)
        if _gl_cache_max_id is not None and cur_max > _gl_cache_max_id:
            _gl_cache_max_id = cur_max
        for gid in sorted(group_ids):
            if gid in _gl_group_rows:
                continue
            rows = (
                await db.execute(
                    select(GitlabEvent.id, GitlabEvent.event_type, GitlabEvent.payload)
                    .where(
                        GitlabEvent.group_id == gid,
                        GitlabEvent.event_type.in_(_GITLAB_EVENT_TYPES),
                    )
                    .order_by(GitlabEvent.id.desc())
                    .limit(_WORKBENCH_EVENT_WINDOW)
                )
            ).all()
            _gl_group_rows[gid] = {
                eid: _compact_gitlab_event(etype, payload) for eid, etype, payload in rows
            }
    merged: list[tuple[int, dict | None]] = []
    for gid in group_ids:
        merged.extend(_gl_group_rows.get(gid, {}).items())
    merged.sort(key=lambda item: item[0], reverse=True)
    return [rec for _eid, rec in merged[:_WORKBENCH_EVENT_WINDOW] if rec is not None]


async def _notify_log_rows(
    db: AsyncSession, group_ids: set[int], cur_max: int | None = None
) -> list[tuple]:
    """返回 group_ids 窗口内（最新 4000 行）的通知日志，按 id 倒序。"""
    global _nl_cache_max_id
    async with _workbench_cache_lock():
        if cur_max is None:
            cur_max = int(
                await db.scalar(select(NotifyLog.id).order_by(NotifyLog.id.desc()).limit(1)) or 0
            )
        loaded = list(_nl_group_rows)
        if _nl_cache_max_id is None:
            _nl_cache_max_id = cur_max
        elif cur_max > _nl_cache_max_id and loaded:
            rows = (
                await db.execute(
                    select(
                        NotifyLog.id,
                        NotifyLog.group_id,
                        NotifyLog.content,
                        NotifyLog.reason,
                        NotifyLog.ok,
                        NotifyLog.created_at,
                    )
                    .where(
                        NotifyLog.id > _nl_cache_max_id,
                        NotifyLog.id <= cur_max,
                        NotifyLog.group_id.in_(loaded),
                    )
                    .order_by(NotifyLog.id)
                )
            ).all()
            touched: set[int] = set()
            for eid, gid, content, reason, ok, created_at in rows:
                bucket = _nl_group_rows.get(gid)
                if bucket is None:
                    continue
                bucket[eid] = (content, reason, ok, created_at)
                touched.add(gid)
            for gid in touched:
                _trim_group_rows(_nl_group_rows[gid], _NOTIFY_LOG_WINDOW)
        if _nl_cache_max_id is not None and cur_max > _nl_cache_max_id:
            _nl_cache_max_id = cur_max
        for gid in sorted(group_ids):
            if gid in _nl_group_rows:
                continue
            rows = (
                await db.execute(
                    select(
                        NotifyLog.id,
                        NotifyLog.content,
                        NotifyLog.reason,
                        NotifyLog.ok,
                        NotifyLog.created_at,
                    )
                    .where(NotifyLog.group_id == gid)
                    .order_by(NotifyLog.id.desc())
                    .limit(_NOTIFY_LOG_WINDOW)
                )
            ).all()
            _nl_group_rows[gid] = {
                eid: (content, reason, ok, created_at)
                for eid, content, reason, ok, created_at in rows
            }
    merged: list[tuple[int, tuple]] = []
    for gid in group_ids:
        merged.extend(_nl_group_rows.get(gid, {}).items())
    merged.sort(key=lambda item: item[0], reverse=True)
    return [row for _eid, row in merged[:_NOTIFY_LOG_WINDOW]]


async def _prewarm_workbench_cache() -> None:
    """进程启动时预热工作台事件缓存并跑一遍默认查询（同时预热 SQLAlchemy 语句编译缓存），
    避免重启后的首个 /api/workbench 冷扫描/冷编译。"""
    from ..db import sessionmaker

    try:
        async with sessionmaker()() as db:
            group_ids = set(
                (await db.scalars(select(System.group_id).distinct())).all()
            )
            if group_ids:
                gl_max, nl_max = await _workbench_cache_max_ids(db)
                await _gitlab_event_records(db, group_ids, gl_max)
                await _notify_log_rows(db, group_ids, nl_max)
            me = await db.scalar(select(Person).order_by(Person.id).limit(1))
            if me is not None:
                await workbench(db=db, _me=me)
    except Exception:  # noqa: BLE001 预热失败不影响服务，首个请求会按需加载
        return


def _issue_blocker(issue) -> bool:
    if not isinstance(issue, dict):
        return False
    sev = str(issue.get("severity") or "").lower()
    return sev in ("high", "critical", "blocker", "p0")


def _merge_blocker(m: MrReview | None, outcome: str | None) -> str | None:
    """自动合并卡点（代码枚举，前端按 i18n 转文案）；已合并/未到评审阶段返回 None。"""
    if outcome == "merged":
        return None
    if outcome == "closed":
        return "closed"
    if m is None:
        return None
    if m.flow_state == "conflict_notified":
        return "conflict"
    if m.flow_state == "hold_not_mergeable":
        return "hold"
    if m.flow_state == "empty_mr_skipped":
        return "empty_mr"
    if m.verdict == "failed":
        return "review_failed"
    if m.verdict == "modify":
        return "review_modify"
    if m.verdict in (None, "", "pending"):
        return "review_pending"
    if m.gate:
        return m.gate
    if m.error:
        return "error"
    return None


_QA_ACTIVE_RUN_STATUSES = ("queued", "preparing", "running", "parsing")


def _qa_derive_status(statuses: list[str], real_failed: int, excluded_runs: int) -> str:
    # 与 qa/app/api/batches.py:derive_status 同口径；qa 是独立服务，不跨包 import
    if not statuses:
        return "empty"
    if any(s in _QA_ACTIVE_RUN_STATUSES for s in statuses):
        return "running"
    if all(s == "cancelled" for s in statuses):
        return "cancelled"
    succeeded = sum(1 for s in statuses if s == "succeeded")
    if succeeded == 0:
        return "excluded" if excluded_runs == len(statuses) else "failed"
    if succeeded < len(statuses):
        return "partial"
    return "completed_with_failures" if real_failed else "completed"


async def _qa_test_summaries(db: AsyncSession, req_ids: list[int]) -> dict[int, dict]:
    """每个需求最新 QA 批次的聚合摘要（测试阶段卡片字段）。

    QA 表与 vega 同库，只读、不建 ORM 映射（create_all 会和 QA 迁移抢建表）；
    口径与 qa/app/api/requirement_tests.py:_summary / batches.py:_run_aggregates 对齐，
    在 Python 侧聚合以避免 PG 专属的 array_agg 函数。
    shortcut: SQLite 测试库没有 qa_* 表，查不到按无测试数据处理。
    """
    if not req_ids:
        return {}
    sql = text(
        """
        SELECT t.requirement_id, t.id AS task_id, b.id AS batch_id,
               b.environment_name, b.created_at,
               (SELECT COUNT(*) FROM qa_task_cases c WHERE c.task_id = b.task_id) AS case_count,
               r.status, r.total, r.passed, r.failed, r.failure_kind,
               r.started_at, r.ended_at
        FROM qa_test_tasks t
        JOIN qa_run_batches b ON b.task_id = t.id
        LEFT JOIN qa_runs r ON r.batch_id = b.id
        WHERE t.requirement_id IN :ids
          AND b.id = (
            SELECT b2.id FROM qa_run_batches b2
            JOIN qa_test_tasks t2 ON t2.id = b2.task_id
            WHERE t2.requirement_id = t.requirement_id
            ORDER BY b2.created_at DESC, b2.id DESC LIMIT 1
          )
        """
    ).bindparams(bindparam("ids", expanding=True))
    try:
        rows = (await db.execute(sql, {"ids": req_ids})).all()
    except Exception:  # noqa: BLE001 测试库/表缺失
        return {}
    buckets: dict[int, dict] = {}
    for (
        rid,
        task_id,
        batch_id,
        env,
        batch_created,
        case_count,
        status,
        total,
        passed,
        failed,
        failure_kind,
        started_at,
        ended_at,
    ) in rows:
        b = buckets.get(rid)
        if b is None:
            b = {
                "task_id": task_id,
                "batch_id": batch_id,
                "statuses": [],
                "total": 0,
                "passed": 0,
                "failed": 0,
                "excluded_runs": 0,
                "excluded_failed": 0,
                "case_count": int(case_count or 0),
                "environment": env,
                "updated_at": batch_created,
                "started_at": None,
                "ended_at": None,
            }
            buckets[rid] = b
        if status is None:
            continue
        b["statuses"].append(status)
        b["total"] += int(total or 0)
        b["passed"] += int(passed or 0)
        b["failed"] += int(failed or 0)
        if failure_kind:
            b["excluded_runs"] += 1
            b["excluded_failed"] += int(failed or 0)
        if started_at is not None and (b["started_at"] is None or started_at < b["started_at"]):
            b["started_at"] = started_at
        if ended_at is not None and (b["ended_at"] is None or ended_at > b["ended_at"]):
            b["ended_at"] = ended_at
    out: dict[int, dict] = {}
    for rid, b in buckets.items():
        statuses = b["statuses"]
        active = any(s in _QA_ACTIVE_RUN_STATUSES for s in statuses)
        total = max(b["total"], b["case_count"])
        remaining = max(0, total - b["passed"] - b["failed"])
        running = remaining if active else 0
        denom = b["passed"] + b["failed"]
        out[rid] = {
            "status": _qa_derive_status(
                statuses, b["failed"] - b["excluded_failed"], b["excluded_runs"]
            ),
            "task_id": str(b["task_id"]) if b["task_id"] is not None else None,
            "batch_id": str(b["batch_id"]) if b["batch_id"] is not None else None,
            "total": total,
            "passed": b["passed"],
            "failed": b["failed"],
            "not_run": 0 if running else remaining,
            "running": running,
            "pass_rate": (b["passed"] / denom) if denom else None,
            "started_at": _iso(b["started_at"]),
            "ended_at": _iso(b["ended_at"]),
            "updated_at": _iso(b["updated_at"]),
            "environment": b["environment"],
        }
    return out


def task_outcome(t: DevTask, m: MrReview | None) -> str | None:
    """单任务终态：merged / failed / closed；None=还在流水线上。"""
    return task_state(t)


def requirement_graduation(
    outcomes: list[str | None], *, terminal_ready: bool = True
) -> str | None:
    """全部任务终态 → 需求收尾（不再上流程图）；全 merged 且部署+测试门槛通过=done，
    有 failed=failed，否则 closed。全 merged 但未部署/未测完返回 None（继续留在工作台）。"""
    if not outcomes or any(o is None for o in outcomes):
        return None
    if all(o == "merged" for o in outcomes):
        return "done" if terminal_ready else None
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

    system_scope = select(System.id)
    if group_id:
        system_scope = system_scope.where(System.group_id == group_id)
    if system_id:
        system_scope = system_scope.where(System.id == system_id)

    # 跟踪初态是「需求定稿」；Bug 没有需求文档，建单即进入跟踪
    final_req_ids = select(RequirementDoc.requirement_id).where(RequirementDoc.is_final.is_(True))
    linked_req_ids = select(RequirementSystem.requirement_id).where(
        RequirementSystem.system_id.in_(system_scope)
    )
    reqs = (
        await db.scalars(
            select(Requirement)
            .options(
                load_only(
                    Requirement.id,
                    Requirement.system_id,
                    Requirement.code,
                    Requirement.title,
                    Requirement.description,
                    Requirement.req_type,
                    Requirement.status,
                    Requirement.claimant_id,
                    Requirement.plan_md,
                    Requirement.rework_round,
                    Requirement.rework_state,
                    Requirement.parent_requirement_id,
                    Requirement.bug_round,
                    Requirement.iteration_branches,
                    Requirement.created_at,
                )
            )
            .where(
                or_(
                    Requirement.system_id.in_(system_scope),
                    Requirement.id.in_(linked_req_ids),
                ),
                or_(Requirement.id.in_(final_req_ids), Requirement.req_type == "bug"),
            )
            .order_by(Requirement.id.desc())
        )
    ).all()
    # Bug 反馈轮次的父需求可能已上线毕业退场：把仍在流程中的 Bug 子需求祖先保留下来，
    # 前端才能从父需求的 deploy 节点拉线到子需求的 plan 节点。
    ancestor_ids: set[int] = set()
    terminal_ready: dict[int, bool] = {}
    initial_req_ids = {r.id for r in reqs}
    maybe_tasks: list[DevTask] = []
    if reqs:
        maybe_tasks = (
            await db.scalars(
                select(DevTask)
                .options(load_only(*_DEV_TASK_FIELDS))
                .where(DevTask.requirement_id.in_(initial_req_ids))
                .order_by(DevTask.id)
            )
        ).all()
        maybe_by_req: dict[int, list[DevTask]] = {}
        for t in maybe_tasks:
            maybe_by_req.setdefault(t.requirement_id, []).append(t)
        req_by_id = {r.id: r for r in reqs}
        terminal_ready = await terminal_ready_map(db, reqs, maybe_by_req)
        active = [
            r
            for r in reqs
            if requirement_graduation(
                [task_outcome(t, None) for t in maybe_by_req.get(r.id, [])],
                terminal_ready=terminal_ready.get(r.id, False) and r.status == "online",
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
    # 负责人只按需求/关联仓系统配置取（与旧实现口径一致：在补齐任务仓之前查询）
    owner_system_ids = list(projects)

    # 复用定稿筛选阶段已取的 DevTask；仅补查新纳入的祖先需求（Bug 父需求）的任务
    final_req_ids = {r.id for r in reqs}
    tasks = [t for t in maybe_tasks if t.requirement_id in final_req_ids]
    extra_task_req_ids = sorted(ancestor_ids - initial_req_ids)
    if extra_task_req_ids:
        extra_tasks = (
            await db.scalars(
                select(DevTask)
                .options(load_only(*_DEV_TASK_FIELDS))
                .where(DevTask.requirement_id.in_(extra_task_req_ids))
                .order_by(DevTask.id)
            )
        ).all()
        tasks.extend(extra_tasks)
        tasks.sort(key=lambda t: t.id)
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
    task_ids = [t.id for t in tasks]
    live_ids = [t.id for t in tasks if t.status in ("queued", "running", "pushed")]
    # MR 初审/放行：取每个 (project, iid) 最新一条（同 MR 多 sha 重推时旧结论作废）
    mr_keys = {
        (t.system_id or r.system_id, t.mr_iid)
        for r in reqs
        for t in by_req.get(r.id, [])
        if t.mr_iid
    }
    # 部署泳道：配置了环境映射的系统 + 已收到过成功部署事件的系统。
    # 后者即使没配映射（事件被跳过 env_not_mapped）也要让工作台看到并提示，不能静默隐藏。
    deploy_systems = {p.id for p in projects.values() if p.deploy_env_map}
    deploy_event_systems: set[int] = set()
    if projects:
        deploy_event_systems = set(
            (
                await db.scalars(
                    select(DeployEvent.system_id)
                    .where(
                        DeployEvent.system_id.in_(list(projects)),
                        DeployEvent.status == "success",
                    )
                    .distinct()
                )
            ).all()
        )
    deploy_systems |= deploy_event_systems
    claimant_ids = {r.claimant_id for r in reqs if r.claimant_id}

    # 定稿文档版本 + 定稿时间；方案讨论 EGM 参与标记 + 两条讨论的专家选择（一次查询元数据）
    docs: dict[int, dict] = {}
    egm_reqs: set[int] = set()
    # 专家归属：两条讨论各取最后一条用户消息的显式选择；未选就是没有，
    # 不回退项目/成员默认（与 requirements.post_plan_message 口径一致）。
    latest_pick: dict[tuple[int, str], str | None] = {}
    plan_versions: dict[int, dict] = {}
    plan_version_numbers: dict[int, int] = {}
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
        # 定稿方案版本 + 定稿时间 + 字数（阶段卡片必要信息，不读 content 大字段）；
        # 顺带缓存本需求下全部版本号，供方案评审版本回填
        rows = (
            await db.execute(
                select(
                    PlanVersion.id,
                    PlanVersion.requirement_id,
                    PlanVersion.version,
                    PlanVersion.created_at,
                    PlanVersion.is_final,
                    case(
                        (PlanVersion.is_final.is_(True), func.length(PlanVersion.content)),
                        else_=0,
                    ),
                )
                .where(PlanVersion.requirement_id.in_(rid_list))
                .order_by(PlanVersion.id)
            )
        ).all()
        for version_id, rid, version, created, is_final, chars in rows:
            plan_version_numbers[version_id] = version
            if is_final:
                plan_versions[rid] = {
                    "version": version,
                    "time": _iso(created),
                    "chars": int(chars or 0),
                }
        rows = (
            await db.execute(
                select(
                    PlanMessage.requirement_id,
                    PlanMessage.role,
                    PlanMessage.mode,
                    PlanMessage.egm,
                    PlanMessage.agent_id,
                )
                .where(PlanMessage.requirement_id.in_(rid_list))
                .order_by(PlanMessage.id)
            )
        ).all()
        for rid, role, mode, egm, aid in rows:
            if mode == "plan" and egm:
                egm_reqs.add(rid)
            if role == "user" and mode in ("requirement", "plan"):
                latest_pick[(rid, mode)] = aid

    # 方案评审里程碑：每个需求返回全部评审（id desc）；任务 mode 随查询带出，避免 N+1；
    # 只取工作台用到的列，report_md（评审全文）很大且不展示
    plan_reviews: dict[int, list[dict]] = {}
    if reqs:
        review_rows = (
            await db.execute(
                select(
                    PlanReview.id,
                    PlanReview.requirement_id,
                    PlanReview.plan_version_id,
                    PlanReview.runner_task_id,
                    PlanReview.status,
                    PlanReview.findings,
                    PlanReview.created_at,
                    PlanReview.updated_at,
                    RunnerTask.payload["review_mode"].label("review_mode"),
                )
                .select_from(PlanReview)
                .outerjoin(RunnerTask, RunnerTask.id == PlanReview.runner_task_id)
                .where(PlanReview.requirement_id.in_([r.id for r in reqs]))
                .order_by(PlanReview.id.desc())
            )
        ).all()
        picked_reviews: dict[int, list] = {}
        for review in review_rows:
            picked_reviews.setdefault(review.requirement_id, []).append(review)
        missing_version_ids = {
            review.plan_version_id
            for bucket in picked_reviews.values()
            for review in bucket
            if review.plan_version_id and review.plan_version_id not in plan_version_numbers
        }
        if missing_version_ids:
            version_rows = (
                await db.execute(
                    select(PlanVersion.id, PlanVersion.version).where(
                        PlanVersion.id.in_(missing_version_ids)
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
                    "blockers": sum(
                        1
                        for finding in (review.findings or [])
                        if str((finding or {}).get("severity") or "").lower() == "blocker"
                    ),
                    "mode": (
                        review.review_mode or "light"
                        if review.runner_task_id
                        else "light"
                    ),
                    "created_at": _iso(review.created_at),
                    "updated_at": _iso(review.updated_at),
                }
                for review in bucket
            ]

    # 多 agent 协作统计：活跃任务的事件里按 parent 分泳道 → 子 agent 个数（去重）/ 事件数
    # 只取事件数 + parent 字段，不传工具调用等大 payload
    agents: dict[int, dict] = {}
    if live_ids:
        rows = (
            await db.execute(
                select(
                    DevTaskEvent.dev_task_id,
                    DevTaskEvent.payload["parent"].label("parent"),
                ).where(DevTaskEvent.dev_task_id.in_(live_ids))
            )
        ).all()
        subs: dict[int, set[str]] = {}
        for tid, parent in rows:
            a = agents.setdefault(tid, {"sub": 0, "events": 0})
            a["events"] += 1
            if parent:
                subs.setdefault(tid, set()).add(parent)
        for tid, ids in subs.items():
            agents[tid]["sub"] = len(ids)

    mrs: dict[tuple[int, int], MrReview] = {}
    if mr_keys:
        rows = (
            await db.scalars(
                select(MrReview)
                .options(
                    load_only(
                        MrReview.id,
                        MrReview.system_id,
                        MrReview.mr_iid,
                        MrReview.head_sha,
                        MrReview.verdict,
                        MrReview.gate,
                        MrReview.pipeline_url,
                        MrReview.flow_state,
                        MrReview.target_branch,
                        MrReview.title,
                        MrReview.summary,
                        MrReview.issues,
                        MrReview.error,
                        MrReview.created_at,
                        MrReview.updated_at,
                    )
                )
                .where(tuple_(MrReview.system_id, MrReview.mr_iid).in_(mr_keys))
                .order_by(MrReview.id)
            )
        ).all()
        for m in rows:
            mrs[(m.system_id, m.mr_iid)] = m

    # 任务耗时 + 抢单节点名：RunnerTask 只取轻量列（不拉 payload/secrets），左连节点名一次取完
    runner_times: dict[int, dict] = {}
    latest_runner_name: dict[int, str | None] = {}
    if task_ids:
        rows = (
            await db.execute(
                select(
                    RunnerTask.dev_task_id,
                    RunnerTask.runner_id,
                    RunnerTask.claimed_at,
                    RunnerTask.finished_at,
                    RunnerNode.name,
                )
                .select_from(RunnerTask)
                .outerjoin(RunnerNode, RunnerNode.id == RunnerTask.runner_id)
                .where(RunnerTask.dev_task_id.in_(task_ids))
                .order_by(RunnerTask.id)
            )
        ).all()
        for tid, rid, claimed, finished, node_name in rows:
            if tid and rid:
                latest_runner_name[tid] = node_name
            rt = runner_times.setdefault(tid, {"started": None, "finished": None})
            if claimed is not None and (rt["started"] is None or claimed < rt["started"]):
                rt["started"] = claimed
            if finished is not None and (rt["finished"] is None or finished > rt["finished"]):
                rt["finished"] = finished
    runners = {
        tid: name for tid, name in latest_runner_name.items() if name is not None
    }

    # CI 流水线明细 & 合并 commit：从已落库的 GitLab webhook 事件按 project/sha/iid 匹配
    # shortcut: 只回溯最近 2000 条相关 webhook 事件，更早的流水线明细视为没有（不编造）；
    # 事件按组做进程内增量缓存（_gitlab_event_records），不再每次请求拉 2000 条大 payload
    pipelines_by_project: dict[int, list[dict]] = {}
    merge_commits: dict[tuple[int, int], str] = {}
    task_notifies: dict[str, dict] = {}
    req_notifies: dict[str, dict] = {}
    agent_name: dict[tuple[int, str], str] = {}  # (组, agent) → 人名
    agent_name_any: dict[str, str] = {}
    if group_ids:
        gl_max, nl_max = await _workbench_cache_max_ids(db)
        for rec in await _gitlab_event_records(db, group_ids, gl_max):
            if rec["kind"] == "pipeline":
                pipelines_by_project.setdefault(rec["project_id"], []).append(rec["pipeline"])
            else:
                merge_commits.setdefault((rec["project_id"], rec["iid"]), rec["sha"])

        # 通知记录：NotifyLog 没有任务/需求外键，按 group 取近期日志，用 code 边界匹配文案
        # shortcut: 只回溯最近 4000 条通知日志；更早的通知按未通知处理
        task_codes = {t.code for t in tasks if t.code}
        req_codes = {r.code for r in reqs if r.code}
        codes = task_codes | req_codes
        if codes:
            codes_sorted = sorted(codes, key=len, reverse=True)
            code_re = re.compile(
                "(?<![A-Za-z0-9])("
                + "|".join(re.escape(c) for c in codes_sorted)
                + ")(?![A-Za-z0-9])"
            )
            # 先用无边界粗匹配跳过不含任何 code 的日志，再对命中日志跑边界精确正则
            coarse_re = re.compile("|".join(re.escape(c) for c in codes_sorted))
            logs = await _notify_log_rows(db, group_ids, nl_max)
            for content, reason, ok, created_at in logs:
                if not content or not coarse_re.search(content):
                    continue
                matched = code_re.findall(content)
                if not matched:
                    continue
                info = {
                    "at": _iso(created_at),
                    "ok": bool(ok),
                    "reason": reason,
                    "channel": "octo",
                }
                for code in matched:
                    if code in task_codes and code not in task_notifies:
                        task_notifies[code] = info
                    if code in req_codes and code not in req_notifies:
                        req_notifies[code] = info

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

    claimants = (
        {
            pid: name
            for pid, name in (
                await db.execute(
                    select(Person.id, Person.name).where(Person.id.in_(claimant_ids))
                )
            ).all()
        }
        if claimant_ids
        else {}
    )
    # 项目负责人（octo 通知对象）：前端「通知项目负责人」卡片直接展示名单
    owners: dict[int, list[str]] = {}
    if owner_system_ids:
        rows = (
            await db.execute(
                select(SystemOwner.system_id, Person.name)
                .join(Person, SystemOwner.person_id == Person.id)
                .where(SystemOwner.system_id.in_(owner_system_ids))
                .order_by(SystemOwner.id)
            )
        ).all()
        for pid, name in rows:
            owners.setdefault(pid, []).append(name)

    test_summaries = await _qa_test_summaries(db, [r.id for r in reqs])

    # 部署触发测试：按需求作用域取部署事件（不能拿系统最近一次部署污染同系统其它需求）
    deploys = {}
    if deploy_systems:
        rows = (
            await db.execute(
                select(
                    DeployEvent.system_id,
                    DeployEvent.environment,
                    DeployEvent.ref,
                    DeployEvent.sha,
                    DeployEvent.status,
                    DeployEvent.deployed_at,
                    DeployEvent.is_virtual,
                )
                .where(
                    DeployEvent.system_id.in_(deploy_systems),
                    DeployEvent.status == "success",
                )
                .order_by(DeployEvent.deployed_at.desc())
            )
        ).all()
        for ev in rows:
            deploys.setdefault(ev.system_id, []).append(ev)

    def deploy_env_mapped(system: System, environment: str) -> bool:
        """该 GitLab 环境是否在系统配置里映射到了 QA 环境（否则部署事件会被跳过）。"""
        return any(
            m.get("gitlab") == environment and m.get("qa")
            for m in (system.deploy_env_map or [])
        )

    def deploy_out(ev: DeployEvent | None) -> dict | None:
        if ev is None:
            return None
        system = projects.get(ev.system_id)
        virtual = bool(ev.is_virtual)
        return {
            "environment": ev.environment,
            "ref": ev.ref,
            "sha": ev.sha,
            "status": ev.status,
            "at": _iso(ev.deployed_at),
            # 虚拟部署（系统不支持自动部署）天然视为映射成功，不提示去补映射
            "mapped": (
                True
                if virtual
                else (deploy_env_mapped(system, ev.environment) if system else True)
            ),
            "virtual": virtual,
        }

    def requirement_deploys(
        r: Requirement, r_tasks: list[DevTask], r_outcomes: list[str | None]
    ) -> dict[int, DeployEvent]:
        """本需求每个关联仓的部署事件：需求已上线，且部署发生在该仓最后一次合入之后。

        各仓合入时间可能错开：按任务归属取该仓自己的最后合入时间，避免先合入仓的部署被后合入仓拖掉；
        该仓没有合并任务时回退到全需求最后合入时间。"""
        if r.status not in ("confirmed", "online"):
            return {}
        merged_by_system: dict[int, datetime] = {}
        for t, outcome in zip(r_tasks, r_outcomes):
            if outcome != "merged":
                continue
            merged_at = as_utc(t.merged_at or t.updated_at)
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
                if as_utc(ev.deployed_at) < last_merge:
                    break  # 每个系统按部署时间倒序，后面只会更早
                found[sid] = ev
                break
        return found

    out = []
    for r in reqs:
        p = projects[r.system_id]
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
            rt = runner_times.get(t.id) or {}
            expert_name = None
            if t.am_agent_id:
                expert_name = (
                    agent_name.get((tp.group_id, t.am_agent_id))
                    or agent_name_any.get(t.am_agent_id)
                    or t.am_agent_id
                )
            mr_out = None
            ci_out = None
            if m is not None:
                issues = m.issues or []
                blockers = sum(1 for issue in issues if _issue_blocker(issue))
                merge_sha = None
                if t.mr_iid is not None:
                    merge_sha = merge_commits.get((tp.gitlab_project_id, t.mr_iid))
                mr_out = {
                    "verdict": m.verdict,
                    "gate": m.gate,
                    "pipeline_url": m.pipeline_url,
                    "flow_state": m.flow_state,
                    "target_branch": m.target_branch
                    or iteration_branch(r, tp_id)
                    or tp.mr_target_branch,
                    "title": m.title,
                    "summary": m.summary,
                    "issues": len(issues),
                    "blockers": blockers,
                    "suggestions": len(issues) - blockers,
                    "merge_commit_sha": merge_sha,
                    "error": m.error,
                    "created_at": _iso(m.created_at),
                    "updated_at": _iso(m.updated_at),
                }
                pipe = None
                if m.head_sha:
                    prefix = m.head_sha[:12]
                    for candidate in pipelines_by_project.get(tp.gitlab_project_id, []):
                        if candidate["sha"].startswith(prefix):
                            pipe = candidate
                            break
                gate_status = m.gate[3:] if (m.gate or "").startswith("ci:") else None
                if pipe and pipe.get("status"):
                    ci_status = pipe["status"]
                elif gate_status:
                    ci_status = gate_status
                elif not m.gate and m.pipeline_url and m.verdict in ("approve", "modify"):
                    # 初审 gate 为空且当时有流水线 → 当时已绿（见 runner_api 初审 gate 口径）
                    ci_status = "success"
                else:
                    ci_status = None
                ci_out = {
                    "status": ci_status,
                    "pipeline_id": pipe.get("id") if pipe else None,
                    "name": pipe.get("name") if pipe else None,
                    "url": (pipe.get("url") if pipe else None) or m.pipeline_url,
                    "duration": pipe.get("duration") if pipe else None,
                    "updated_at": (
                        (pipe.get("updated_at") if pipe else None) or _iso(m.updated_at)
                    ),
                    "failed_jobs": pipe.get("failed_jobs", []) if pipe else [],
                }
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
                    "expert_name": expert_name,
                    "mr_iid": t.mr_iid,
                    "mr_url": t.mr_url,
                    "error": t.error,
                    "outcome": outcome,
                    "merge_blocker": _merge_blocker(m, outcome),
                    "agents": agents.get(t.id),
                    "notify": task_notifies.get(t.code),
                    "created_at": _iso(t.created_at),
                    "started_at": _iso(rt.get("started")),
                    "finished_at": _iso(rt.get("finished")),
                    "updated_at": _iso(t.updated_at),
                    "merged_at": _iso(t.merged_at),
                    "mr": mr_out,
                    "ci": ci_out,
                }
            )
        if requirement_graduation(outcomes, terminal_ready=terminal_ready.get(r.id, False) and r.status == "online") and r.id not in ancestor_ids:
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
                    # 未配映射但命中了部署事件时也画部署节点，由卡片明确提示去补映射
                    "deploy_on": (
                        bool(sp.deploy_env_map)
                        or sp.auto_deploy is False
                        or sid in deps_by_system
                    ),
                    "owners": owners.get(sp.id, []),
                    "deploy": deploy_out(sdep),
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
                # Bug 反馈卡摘要（原始反馈内容前 240 字）；父需求与来源部署在下面的第二遍补齐
                "bug_summary": (
                    ((r.description or "").strip()[:240] or None) if r.req_type == "bug" else None
                ),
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
                "plan_reviews": plan_reviews.get(r.id, []),  # 全部方案评审（id desc）
                # 轨道按项目配置裁剪：没配就没有这两段，终点改为 octo 通知负责人
                "review_on": bool(p.audit_prefixes),
                "merge_on": bool(p.auto_approve_prefixes),
                "owners": owners.get(p.id, []),
                "doc_agent": expert(r, p, "requirement"),  # 协助写需求的专家
                "plan_agent": expert(r, p, "plan"),  # 共同编写方案的专家
                # 部署/测试泳道：系统配了映射或命中本需求作用域的部署事件时画
                "deploy_on": (
                    bool(p.deploy_env_map) or p.auto_deploy is False or p.id in deps_by_system
                ),
                # 方案返工回路：只要有返工轮次就输出（复审通过后 state 为空，返工仍进入开发/完成展示）
                "rework": (
                    {"round": r.rework_round, "state": r.rework_state}
                    if (r.rework_round or 0) > 0
                    else None
                ),
                "deploy": deploy_out(dep),
                "test": test_summaries.get(r.id),
                "notify": req_notifies.get(r.code),
                "tasks": task_items,
            }
        )
    # Bug 反馈卡需要父需求信息与父需求上线时的部署环境/sha；父需求可能排在子需求后面，统一补一遍
    out_by_id = {item["id"]: item for item in out}
    for item in out:
        pid = item.get("parent_requirement_id")
        if item.get("req_type") != "bug" or not pid:
            continue
        parent = out_by_id.get(pid)
        if not parent:
            continue
        item["parent_code"] = parent.get("code")
        item["parent_title"] = parent.get("title")
        dep = parent.get("deploy")
        if dep:
            item["source_deploy"] = {
                "environment": dep.get("environment"),
                "ref": dep.get("ref"),
                "sha": dep.get("sha"),
                "status": dep.get("status"),
                "at": dep.get("at"),
                "mapped": dep.get("mapped", True),
            }
    return {"requirements": out, "default_group_id": default_group_id}
