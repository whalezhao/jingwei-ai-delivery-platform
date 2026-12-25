"""开发任务：列表 / 详情 / 派发（入队 dev_task）。"""

from __future__ import annotations

import hashlib
import logging
import re

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from ..auth import current_person
from ..config import get_settings
from ..crypto import decrypt
from ..db import get_db
from ..llm import am_user_key, build_claude_env, resolve_llm
from ..models import (
    DevGroup,
    DevTask,
    DevTaskEvent,
    GroupMember,
    Person,
    PersonGitlabAccount,
    System,
    Requirement,
    RequirementDoc,
)
from ..numbering import gen_session_id
from ..queue import enqueue
from ..bug_feedback import mr_target_branch, previous_mr_baseline, task_base_branch
from ..plan_scope import NO_CHANGE, UNKNOWN, parse_plan_scope, parse_rework_scope
from ..schemas import DevTaskOut
from .requirements import _can_open, _linked_systems  # 需求详情可见性与多仓关联共用同一口径

router = APIRouter(prefix="/api/dev-tasks", tags=["dev-tasks"])
log = logging.getLogger(__name__)


async def _get_open_task(db: AsyncSession, task_id: int, me: Person) -> DevTask:
    """任务详情含需求文档与方案正文，必须和需求详情同权：非认领人 403。

    可见性直接用需求池那套 _can_open，避免两处口径漂移。
    """
    from .requirements import _can_open

    task = await db.get(DevTask, task_id)
    if not task:
        raise HTTPException(404, "任务不存在")
    req = await db.get(Requirement, task.requirement_id)
    if not req or not _can_open(req, me):
        raise HTTPException(403, "需求已被他人认领，无权查看")
    return task


def task_to_out(
    t: DevTask,
    runner_name: str | None = None,
    can_open: bool = True,
    system_name: str | None = None,
) -> dict:
    return DevTaskOut(
        id=t.id,
        requirement_id=t.requirement_id,
        system_id=t.system_id,
        system_name=system_name,
        code=t.code,
        title=t.title,
        scope=t.scope,
        status=t.status,
        creator_id=t.creator_id,
        branch=t.branch,
        mr_iid=t.mr_iid,
        mr_url=t.mr_url,
        runner_name=runner_name,
        error=t.error,
        dispatch_error=t.dispatch_error,
        retry_count=t.retry_count or 0,
        created_at=str(t.created_at) if t.created_at else None,
        can_open=can_open,
    ).model_dump()


async def _runner_names(db: AsyncSession, task_ids: list[int]) -> dict[int, str]:
    """dev_task_id → 抢单节点名（取最新一次认领）。"""
    if not task_ids:
        return {}
    from ..models import RunnerNode, RunnerTask

    rows = (
        await db.execute(
            select(RunnerTask.dev_task_id, RunnerTask.runner_id)
            .where(RunnerTask.dev_task_id.in_(task_ids))
            .order_by(RunnerTask.id)
        )
    ).all()
    latest = {tid: rid for tid, rid in rows if tid and rid}
    names = {
        n.id: n.name
        for n in (
            await db.scalars(select(RunnerNode).where(RunnerNode.id.in_(list(set(latest.values())))))
        ).all()
    }
    return {tid: names[rid] for tid, rid in latest.items() if rid in names}


@router.get("", response_model=list[DevTaskOut])
async def list_tasks(
    requirement_id: int | None = None,
    system_id: int | None = None,
    group_id: int | None = None,
    project_id: int | None = None,
    status: str | None = None,
    q: str | None = None,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> list[DevTaskOut]:
    # 列表输出（DevTaskOut）不含 snapshot（每次执行的模型/prompt 快照，可能很大），不取它
    stmt = select(DevTask).options(
        load_only(
            DevTask.id,
            DevTask.requirement_id,
            DevTask.system_id,
            DevTask.code,
            DevTask.title,
            DevTask.scope,
            DevTask.status,
            DevTask.creator_id,
            DevTask.branch,
            DevTask.mr_iid,
            DevTask.mr_url,
            DevTask.error,
            DevTask.dispatch_error,
            DevTask.retry_count,
            DevTask.created_at,
        )
    ).order_by(DevTask.id.desc())
    if requirement_id:
        stmt = stmt.where(DevTask.requirement_id == requirement_id)
    if system_id:
        # 任务按所属仓筛；加列前的旧任务（system_id 为空）回落到需求主仓
        stmt = stmt.where(
            or_(
                DevTask.system_id == system_id,
                and_(
                    DevTask.system_id.is_(None),
                    DevTask.requirement_id.in_(
                        select(Requirement.id).where(Requirement.system_id == system_id)
                    ),
                ),
            )
        )
    if group_id:
        stmt = stmt.where(
            DevTask.requirement_id.in_(
                select(Requirement.id)
                .join(System, Requirement.system_id == System.id)
                .where(System.group_id == group_id)
            )
        )
    if project_id:
        stmt = stmt.where(
            DevTask.requirement_id.in_(
                select(Requirement.id)
                .join(System, Requirement.system_id == System.id)
                .join(DevGroup, DevGroup.id == System.group_id)
                .where(DevGroup.project_id == project_id)
            )
        )
    if status:
        stmt = stmt.where(DevTask.status == status)
    term = (q or "").strip().lower()
    if term:
        # autoescape：用户输入里的 % / _ 按字面匹配，不当通配符
        stmt = stmt.where(
            or_(
                func.lower(DevTask.code).contains(term, autoescape=True),
                func.lower(DevTask.title).contains(term, autoescape=True),
            )
        )
    rows = (await db.scalars(stmt)).all()
    runners = await _runner_names(db, [t.id for t in rows])
    reqs = {
        r.id: r
        for r in (
            await db.scalars(
                select(Requirement).where(Requirement.id.in_([t.requirement_id for t in rows] or [0]))
            )
        ).all()
    }
    systems = {
        s.id: s.name
        for s in (
            await db.scalars(
                select(System).where(System.id.in_([t.system_id for t in rows if t.system_id] or [0]))
            )
        ).all()
    }
    # can_open 让前端把「详情」入口按需求可见性灰掉，而不是点进去才 403
    return [
        task_to_out(
            t,
            runners.get(t.id),
            t.requirement_id in reqs and _can_open(reqs[t.requirement_id], me),
            systems.get(t.system_id),
        )
        for t in rows
    ]


@router.get("/{task_id}", response_model=DevTaskOut)
async def get_task(
    task_id: int, db: AsyncSession = Depends(get_db), me: Person = Depends(current_person)
) -> DevTaskOut:
    task = await db.get(DevTask, task_id)
    if not task:
        raise HTTPException(404, "任务不存在")
    from .requirements import _can_open

    req = await db.get(Requirement, task.requirement_id)
    return task_to_out(task, can_open=bool(req) and _can_open(req, me))


@router.get("/{task_id}/detail")
async def task_detail(
    task_id: int, db: AsyncSession = Depends(get_db), me: Person = Depends(current_person)
) -> dict:
    """任务详情页聚合：定稿需求（文档定稿版本）+ 同需求拆解任务 + 定稿方案 md + SSE 过滤用 runner 任务号。"""
    from ..models import PlanVersion, RunnerTask

    task = await _get_open_task(db, task_id, me)
    req = await db.get(Requirement, task.requirement_id)
    # 详情的「项目」= 本任务所属仓，不是需求主仓（多仓需求两者可能不同）
    project = await db.get(System, task.system_id or req.system_id)

    siblings = (
        await db.scalars(select(DevTask).where(DevTask.requirement_id == req.id).order_by(DevTask.id))
    ).all()
    runners = await _runner_names(db, [t.id for t in siblings])
    systems = {
        s.id: s.name
        for s in (
            await db.scalars(
                select(System).where(
                    System.id.in_([t.system_id for t in siblings if t.system_id] or [0])
                )
            )
        ).all()
    }

    final_doc = await db.scalar(
        select(RequirementDoc)
        .where(RequirementDoc.requirement_id == req.id, RequirementDoc.is_final.is_(True))
        .order_by(RequirementDoc.id.desc())
    )
    final_plan = await db.scalar(
        select(PlanVersion)
        .where(PlanVersion.requirement_id == req.id, PlanVersion.is_final.is_(True))
        .order_by(PlanVersion.id.desc())
    )
    rt_ids = list(
        (
            await db.scalars(
                select(RunnerTask.id).where(RunnerTask.dev_task_id == task.id).order_by(RunnerTask.id)
            )
        ).all()
    )
    return {
        "task": task_to_out(task, runners.get(task.id), system_name=systems.get(task.system_id)),
        "requirement": {
            "id": req.id,
            "code": req.code,
            "title": req.title,
            "description": req.description,
            "status": req.status,
            "plan_md": req.plan_md,
        },
        "system": {"id": project.id, "name": project.name} if project else None,
        "final_doc": (
            {"id": final_doc.id, "filename": final_doc.filename, "version": final_doc.version}
            if final_doc
            else None
        ),
        # 老需求没有版本表时退回 req.plan_md（version 0 表示非版本化）
        "final_plan": (
            {"version": final_plan.version, "content": final_plan.content}
            if final_plan
            else ({"version": 0, "content": req.plan_md} if req.plan_md else None)
        ),
        "tasks": [
            task_to_out(t, runners.get(t.id), system_name=systems.get(t.system_id))
            for t in siblings
        ],
        "runner_task_ids": rt_ids,
    }


@router.get("/{task_id}/events")
async def task_events(
    task_id: int, db: AsyncSession = Depends(get_db), me: Person = Depends(current_person)
) -> list[dict]:
    """AI 干活过程回放：runner 留痕的思考/文本/工具调用/结果，按序返回全部事件。"""
    # 过程事件里有 AI 读到的文档/代码内容，同样按需求可见性收紧
    await _get_open_task(db, task_id, me)
    rows = (
        await db.scalars(
            select(DevTaskEvent)
            .where(DevTaskEvent.dev_task_id == task_id)
            .order_by(DevTaskEvent.seq.desc())
        )
    ).all()
    return [{"seq": r.seq, "kind": r.kind, **(r.payload or {})} for r in reversed(rows)]


GIT_RULES = """## Git 门禁（必须遵守）
- 只在当前分支上提交，不要切换/创建其他分支，不要 push
- 提交信息按 Angular 规范：<type>(<scope>): <subject>。**目标仓库自己的提交校验优先**：
  提交前先看仓库的 commitlint / .gitlab-ci.yml / .git/hooks 里的提交信息规则。
  仓库要求 feat/fix 必须带 ID（如 `feat(#123): ...`）时，用**任务编号的最后一段**作为 ID：
  任务 TASK-…-1 → `feat(#1): <主题>`；没有这类要求时 scope 用需求编号，如 feat(REQ-XXX-2610-001): 实现xx
- 主题用中文、命令式、句尾无句号
- 完成后 git commit 即可，MR 与 push 由系统执行
"""


DEV_AM_RULE = """## 团队知识与技能（agent-memory）
- 系统提示里有 `<knowledge_tools>` 块时：严格按块里给的资源 url 和 `x-tdai-service-id` 头用 `curl` 调 `tools/list`、`tools/call` 查 wiki/设计知识；不要猜地址、换 host 试探。设计背景、业务意图、团队规范/用法（「为什么这么设计」「应该怎么用」）先查 wiki。
- 系统提示里有 `<skill_tools>` 块时：严格按块里给的地址、请求头和 curl 模板调用 `skill-bridge`（如 `skill_search`、`skill_view`）查询/加载团队技能与最佳实践。
- 系统提示里有 `<tdai_memory_tools>` 块时：严格按块里给的地址、请求头和 curl 模板调用 `memory-bridge` 查询历史记忆与决策。
- 没有这些块时只影响 wiki/技能/记忆查询，不影响正常开发；不要自行探测或假设 agent-memory 地址。
"""


def _contract_section(plan_md: str | None) -> str:
    """从定稿方案里截出「## 接口契约」一节，任务提示词单独摆出来。

    多仓需求里每个任务只改一个仓，跨仓字段/方向/兼容策略最容易在这一仓被改歪，
    不能指望模型从整篇方案里自己翻出来。
    """
    if not plan_md:
        return ""
    m = re.search(r"^##\s*接口契约[^\n]*\n.*?(?=^##\s|\Z)", plan_md, re.S | re.M)
    return m.group(0).strip() if m else ""


def _repo_section(
    req: Requirement, systems: list[System], project: System, tasks: list[DevTask]
) -> str:
    """多仓需求的仓库分工段：把本任务与同需求其它仓的任务号摆在一起，避免越界改。"""
    if len(systems) <= 1:
        return ""
    by_system: dict[int, DevTask] = {}
    for t in tasks:
        by_system.setdefault(t.system_id or req.system_id, t)
    lines = []
    for s in systems:
        other = by_system.get(s.id)
        who = "本任务" if s.id == project.id else (f"任务 {other.code}" if other else "无任务")
        lines.append(f"- {s.path}（{s.name}）：{who}")
    return (
        f"## 需求关联仓库（共 {len(systems)} 个仓）\n"
        + "\n".join(lines)
        + f"\n本任务只修改 {project.path}，不要改其它仓库；跨仓接口按下面「## 接口契约」"
        "对齐字段与兼容策略。\n"
    )


async def _creator_gitlab(
    db: AsyncSession, group: DevGroup, creator: Person
) -> tuple[str | None, PersonGitlabAccount | None, str | None]:
    """本人在本组绑定的 GitLab 身份：返回 (token, account, 错误原因)。

    组机器账号只用于平台级只读操作；开发任务的 push/MR 必须用本人账号，
    否则多组之间没有权限隔离、提交也会记到机器账号头上。
    """
    if not group.gitlab_base_url:
        return None, None, "研发组未配置 GitLab"
    gm = await db.scalar(
        select(GroupMember).where(GroupMember.group_id == group.id, GroupMember.person_id == creator.id)
    )
    if not gm or not gm.gitlab_account_id:
        return None, None, "该成员未绑定本研发组的 GitLab 账号"
    acc = await db.get(PersonGitlabAccount, gm.gitlab_account_id)
    if not acc:
        return None, None, "绑定的 GitLab 账号不存在"
    if acc.base_url.rstrip("/") != group.gitlab_base_url.rstrip("/"):
        return None, None, "绑定的 GitLab 账号不属于本组的 GitLab 实例"
    token = decrypt(get_settings().secret_key, acc.token_enc)
    if not token:
        return None, None, "绑定的 GitLab 账号缺少 token"
    return token, acc, None


async def _branch_config_error(
    base_branch: str | None,
    target_branch: str | None,
) -> str | None:
    """入队前校验分支配置非空。"""
    if not base_branch:
        return "开发基准分支为空"
    if not target_branch:
        return "MR 目标分支为空"
    return None


async def enqueue_dev_task(
    db: AsyncSession,
    task: DevTask,
    req: Requirement,
    project: System,
    group: DevGroup,
    base_baseline: dict | None = None,
    *,
    resume: bool = False,
) -> tuple[str | None, str | None]:
    """构造每任务独立的 prompt/分支并入队（confirm 自动入池与手工派发共用）。

    返回 (branch, error)：没有可用的 GitLab 身份或分支配置非法时 branch 为空、error 写明原因，
    任务留 pending 并把原因写到 task.dispatch_error，界面上能直接看到为什么没动。
    resume=True 时 payload 带 resume，runner 会保留中断前的 worktree 进度继续执行。
    """
    # 任务所属仓优先：多仓需求下调用方可能仍按需求主仓传 project
    if task.system_id and project.id != task.system_id:
        project = await db.get(System, task.system_id) or project
    fallback_base = task_base_branch(req, project)
    baseline = base_baseline
    if baseline is None:
        # 手工派发/定时补派等入口没显式传基线时，同样按该需求该仓最近一轮 MR 派生
        baseline = await previous_mr_baseline(db, req, project, group)
    base_branch = (baseline or {}).get("base_branch") or fallback_base
    base_sha = (baseline or {}).get("base_sha") or None
    target_branch = mr_target_branch(req, project)
    branch_err = await _branch_config_error(base_branch, target_branch)
    if branch_err:
        task.dispatch_error = f"分支配置错误：{branch_err}"
        return None, task.dispatch_error
    creator = await db.get(Person, task.creator_id)
    gm = await db.scalar(
        select(GroupMember).where(GroupMember.group_id == group.id, GroupMember.person_id == creator.id)
    )
    token, acc, err = await _creator_gitlab(db, group, creator)
    if not token:
        task.dispatch_error = err or "研发组未配置 GitLab"
        return None, task.dispatch_error

    username = (acc.username if acc else None) or creator.gitlab_username or creator.name
    # 每任务独立分支（t<n}）：同需求多任务并行 push 不会互相覆盖
    n = task.code.rsplit("-", 1)[-1]
    branch = f"feature/{project.code_prefix.lower()}/{username}/{req.code}/t{n}"
    all_docs = (
        await db.scalars(select(RequirementDoc).where(RequirementDoc.requirement_id == req.id))
    ).all()
    # 多版本文档只下发定稿版（历史版本是过程稿，不进 AI 上下文）；无定稿标记的旧数据全量兜底
    docs = [d for d in all_docs if d.is_final] or all_docs

    systems = await _linked_systems(db, req)
    # 方案明确标注本仓无改动 → 允许 runner 不产生文件改动直接收尾；未知/有改动沿用旧行为
    # 返工任务按「本轮返工是否有改动」标记判定（缺标记回退整份方案口径）
    scope = (
        parse_rework_scope(req.plan_md, systems)
        if task.rework_round
        else parse_plan_scope(req.plan_md, systems)
    )
    expect_change = scope.statuses.get(project.id, UNKNOWN) != NO_CHANGE
    siblings = (
        await db.scalars(
            select(DevTask).where(DevTask.requirement_id == req.id, DevTask.id != task.id)
        )
    ).all()
    repo_section = _repo_section(req, systems, project, [task, *siblings])
    contract = _contract_section(req.plan_md)

    scope_lines = f"任务范围：{task.scope}\n" if task.scope else ""
    boundary = (
        "\n本任务只负责上述范围；同一需求的其他任务由其他 AI 并行完成，不要实现它们的范围。\n"
        if task.scope
        else ""
    )
    baseline_line = f"，基线提交 {base_sha}" if base_sha else ""
    rework_section = ""
    if baseline:
        prev_iid = baseline.get("mr_iid") or baseline.get("merged_mr_iid")
        rework_section = (
            "\n## 返工接续\n"
            f"本轮为返工，上一轮改动已在 `{base_branch}@{base_sha}`（MR !{prev_iid}）。"
            "本轮必须基于该基线增量修改；不要重做上一轮已落地内容；只改本次评审问题涉及范围。\n"
        )
    prompt = f"""你是开发工程师，负责实现以下开发任务。

{GIT_RULES}
{DEV_AM_RULE}
## 任务
任务编号：{task.code}
任务：{task.title or req.title}
需求编号：{req.code}《{req.title}》
项目：{project.path}（基准分支 {base_branch}{baseline_line}，工作分支 {branch}，已为你准备好 worktree）
{repo_section}
{scope_lines}{boundary}{rework_section}
## 接口契约
{contract or '（无跨仓接口变化）'}

## 已确认的执行计划
{req.plan_md or '（无）'}

请按计划实现，写完代码后提交 commit（遵守上面的 Git 门禁）。不要 push。
"""
    target = resolve_llm(creator, group)
    env = build_claude_env(
        target,
        team_id=project.am_team_id or group.am_team_id,
        agent_id=project.am_agent_id or (gm.am_agent_id if gm else None),
        user_key=am_user_key(creator),
        conversation_id=f"vega-dev-{task.id}",
    )

    payload = {
        "dev_task_id": task.id,
        "requirement_id": req.id,
        "session_id": gen_session_id(),
        "git_http_url": f"{group.gitlab_base_url.rstrip('/')}/{project.path}.git",
        "default_branch": project.default_branch,
        "base_branch": base_branch,
        "base_sha": base_sha,
        "branch": branch,
        "expect_change": expect_change,
        "prompt": prompt,
        # 文档只传清单：runner 下载原始文件到节点，模型按路径用 document skills 读取
        "docs": [{"id": d.id, "filename": d.filename} for d in docs],
    }
    if resume:
        payload["resume"] = True
    task.branch = branch
    task.status = "queued"
    task.dispatch_error = None
    task.error = None
    # 运行快照：模型/prompt/AM 绑定固定下来，事后才能解释「为什么这次是这个结果」
    task.snapshot = {
        "model": target.model or "",
        "model_source": target.source,
        "effort": target.effort or "",
        "am_team": project.am_team_id or group.am_team_id or "",
        "am_agent": project.am_agent_id or (gm.am_agent_id if gm else None) or "",
        "prompt_sha": hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:16],
        "session_id": payload["session_id"],
        "base_branch": base_branch,
        "base_sha": base_sha,
        "continued_from_mr": (baseline or {}).get("mr_iid")
        or (baseline or {}).get("merged_mr_iid"),
        "parent_task_id": (baseline or {}).get("task_id"),
    }
    await enqueue(
        db,
        type="dev_task",
        payload=payload,
        secrets={"git_token": token, "claude_env": env},
        dev_task_id=task.id,
        requirement_id=req.id,
    )
    return branch, None


@router.post("/{task_id}/dispatch")
async def dispatch_task(
    task_id: int, db: AsyncSession = Depends(get_db), me: Person = Depends(current_person)
) -> dict:
    task = await db.get(DevTask, task_id)
    if not task:
        raise HTTPException(404, "任务不存在")
    if task.status not in ("pending", "failed"):
        raise HTTPException(400, f"任务状态 {task.status} 不可派发")
    if task.creator_id != me.id and not me.is_admin:
        raise HTTPException(403, "只有下发人可派发")

    if task.status == "failed" and task.mr_iid:
        # 已有 MR 的失败任务再次派发：直接恢复 mr_created，不再跑 runner 重复建 MR
        task.status = "mr_created"
        task.error = None
        task.dispatch_error = None
        task.retry_count = 0
        await db.commit()
        log.info(
            "dev task %s already has MR !%s, restored to mr_created on redispatch",
            task.code,
            task.mr_iid,
        )
        return {"ok": True, "branch": task.branch, "reused_mr_iid": task.mr_iid}

    req = await db.get(Requirement, task.requirement_id)
    project = await db.get(System, task.system_id or req.system_id)
    group = await db.get(DevGroup, project.group_id)
    creator = await db.get(Person, task.creator_id)
    _token, _acc, err = await _creator_gitlab(db, group, creator)
    if err:
        raise HTTPException(400, err)

    # 人工重派给一轮新的自动重试预算
    task.retry_count = 0
    branch, err = await enqueue_dev_task(db, task, req, project, group)
    await db.commit()
    if err:
        raise HTTPException(400, err)
    return {"ok": True, "branch": branch}
