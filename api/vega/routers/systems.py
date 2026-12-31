from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import current_person, require_admin
from ..config import get_settings
from ..crypto import decrypt
from ..db import get_db
from ..gitlab import GitlabClient, client_ctx
from ..llm import am_user_key, build_claude_env, resolve_llm
from ..models import (
    DevGroup,
    EgmReport,
    Person,
    PlanVersion,
    Requirement,
    RequirementDoc,
    RequirementSystem,
    System,
    SystemOwner,
    SystemPM,
    SystemQaOwner,
    utcnow,
)
from ..numbering import gen_session_id
from ..person_links import person_ids, set_persons
from ..preview_runner import validate_preview_config
from ..queue import enqueue
from ..schemas import EgmJobIn, EgmReportOut, SystemIn, SystemOut, SystemUpd

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/systems", tags=["systems"])


async def can_edit_system(db: AsyncSession, me: Person, system_id: int) -> bool:
    """管理员或该系统的系统负责人/技术负责人/测试负责人可编辑系统配置。"""
    if me.is_admin:
        return True
    for model in (SystemOwner, SystemPM, SystemQaOwner):
        hit = await db.scalar(
            select(model.id)
            .where(model.system_id == system_id, model.person_id == me.id)
            .limit(1)
        )
        if hit is not None:
            return True
    return False


def mask_preview_config(config, can_edit: bool):
    """预览配置可能含业务密钥（env / headers / cookies）：无编辑权限的调用方只返回键名，值遮盖为 ***。

    返回深拷贝，不改动 ORM 上的原配置；有编辑权限（管理员/系统负责人等）仍拿到原值供编辑弹窗使用。
    """
    if can_edit or not isinstance(config, dict):
        return config
    import copy

    masked = copy.deepcopy(config)

    def _mask(node) -> None:
        if isinstance(node, dict):
            for key, val in node.items():
                if key in ("env", "headers") and isinstance(val, dict):
                    node[key] = {str(k): "***" for k in val}
                elif key == "cookies" and isinstance(val, dict):
                    node[key] = {str(k): "***" for k in val}
                elif key == "cookies" and isinstance(val, str):
                    node[key] = "***"
                else:
                    _mask(val)
        elif isinstance(node, list):
            for item in node:
                _mask(item)

    _mask(masked)
    return masked


def system_to_out(
    p: System,
    tech_lead_ids: list[int],
    owner_ids: list[int],
    qa_owner_ids: list[int],
    can_edit: bool = False,
) -> dict:
    return {
        "id": p.id,
        "group_id": p.group_id,
        "gitlab_project_id": p.gitlab_project_id,
        "path": p.path,
        "name": p.name,
        "code_prefix": p.code_prefix,
        "default_branch": p.default_branch,
        "dev_base_branch": p.dev_base_branch,
        "mr_target_branch": p.mr_target_branch,
        "tech_lead_person_ids": tech_lead_ids,
        "owner_person_ids": owner_ids,
        "qa_owner_person_ids": qa_owner_ids,
        "audit_prefixes": p.audit_prefixes,
        "auto_approve_prefixes": p.auto_approve_prefixes,
        "deploy_env_map": p.deploy_env_map,
        "deploy_refs": p.deploy_refs,
        "auto_deploy": bool(p.auto_deploy) if p.auto_deploy is not None else True,
        "am_team_id": p.am_team_id,
        "am_agent_id": p.am_agent_id,
        "preview_config": mask_preview_config(p.preview_config, can_edit),
        "can_edit": can_edit,
    }


async def _person_ids_by_system(db: AsyncSession, model, ids: list[int]) -> dict[int, list[int]]:
    """一次查询把 system_id → person_id 列表分组，替代每系统 N 次 person_ids。"""
    out: dict[int, list[int]] = {}
    if not ids:
        return out
    rows = (
        await db.execute(
            select(model.system_id, model.person_id)
            .where(model.system_id.in_(ids))
            .order_by(model.id)
        )
    ).all()
    for sid, pid in rows:
        out.setdefault(sid, []).append(pid)
    return out


@router.get("", response_model=list[SystemOut])
async def list_projects(
    group_id: int | None = None,
    project_id: int | None = None,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> list[SystemOut]:
    q = select(System).order_by(System.id)
    if group_id:
        q = q.where(System.group_id == group_id)
    if project_id:
        q = q.where(
            System.group_id.in_(select(DevGroup.id).where(DevGroup.project_id == project_id))
        )
    rows = (await db.scalars(q)).all()
    ids = [p.id for p in rows]
    leads = await _person_ids_by_system(db, SystemPM, ids)
    owners = await _person_ids_by_system(db, SystemOwner, ids)
    qa_owners = await _person_ids_by_system(db, SystemQaOwner, ids)
    out: list[SystemOut] = []
    for p in rows:
        lead = leads.get(p.id, [])
        owner = owners.get(p.id, [])
        qa = qa_owners.get(p.id, [])
        out.append(
            system_to_out(
                p,
                lead,
                owner,
                qa,
                can_edit=me.is_admin or me.id in lead or me.id in owner or me.id in qa,
            )
        )
    return out


async def _gitlab_refs(
    db: AsyncSession, group_id: int, gitlab_project_id: int
) -> tuple[set[str], set[str]]:
    """用研发组 GitLab 凭据拉取项目的分支与 tag；不可用时返回 400（不静默放行）。"""
    group = await db.get(DevGroup, group_id)
    token = (
        decrypt(get_settings().secret_key, group.gitlab_token_enc)
        if group and group.gitlab_token_enc
        else None
    )
    if not group or not group.gitlab_base_url or not token:
        raise HTTPException(400, "研发组未配置 GitLab，无法校验分支/tag 是否存在")
    gl = GitlabClient(group.gitlab_base_url, token)
    try:
        async with client_ctx() as client:
            branches = await gl.list_branches(client, gitlab_project_id)
            tags = await gl.list_tags(client, gitlab_project_id)
    except Exception as e:  # noqa: BLE001 外部 GitLab 不可用 → 400 明确说明无法校验
        raise HTTPException(400, f"GitLab 不可用，无法校验分支/tag：{e}") from e
    return (
        {b["name"] for b in branches if b.get("name")},
        {t["name"] for t in tags if t.get("name")},
    )


async def _validate_branch_config(
    db: AsyncSession,
    *,
    group_id: int,
    gitlab_project_id: int,
    default_branch: str,
    mr_target_branch: str,
    dev_base_branch: str | None,
) -> None:
    """保存系统前的分支防呆：分支真实存在。"""
    branches, tags = await _gitlab_refs(db, group_id, gitlab_project_id)
    if default_branch not in branches:
        raise HTTPException(400, f"默认分支 {default_branch} 不存在")
    if mr_target_branch not in branches:
        raise HTTPException(400, f"MR 目标分支 {mr_target_branch} 不存在")
    dev = (dev_base_branch or "").strip()
    if not dev:
        return
    if dev not in branches and dev not in tags:
        raise HTTPException(400, f"AI 开发基准分支 {dev} 不存在（分支或 tag）")


@router.post("", response_model=SystemOut)
async def create_project(
    body: SystemIn, db: AsyncSession = Depends(get_db), admin: Person = Depends(require_admin)
) -> SystemOut:
    try:
        validate_preview_config(body.preview_config)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    dup = await db.scalar(
        select(System).where(
            System.group_id == body.group_id, System.gitlab_project_id == body.gitlab_project_id
        )
    )
    if dup:
        raise HTTPException(400, "该系统已在该研发组下")
    if body.run_egm_bootstrap:
        group = await db.get(DevGroup, body.group_id)
        if not group or not (
            group.gitlab_base_url and decrypt(get_settings().secret_key, group.gitlab_token_enc)
        ):
            raise HTTPException(400, "研发组未配置 GitLab，无法自动生成 EGM 文档树")
    await _validate_branch_config(
        db,
        group_id=body.group_id,
        gitlab_project_id=body.gitlab_project_id,
        default_branch=body.default_branch,
        mr_target_branch=body.mr_target_branch,
        dev_base_branch=body.dev_base_branch,
    )
    project = System(
        group_id=body.group_id,
        gitlab_project_id=body.gitlab_project_id,
        path=body.path,
        name=body.name,
        code_prefix=body.code_prefix.upper(),
        default_branch=body.default_branch,
        dev_base_branch=(body.dev_base_branch or "").strip() or None,
        mr_target_branch=body.mr_target_branch,
        audit_prefixes=body.audit_prefixes,
        auto_approve_prefixes=body.auto_approve_prefixes,
        deploy_env_map=body.deploy_env_map,
        deploy_refs=body.deploy_refs,
        auto_deploy=body.auto_deploy,
        preview_config=body.preview_config,
    )
    db.add(project)
    await db.flush()
    await set_persons(db, SystemPM, body.tech_lead_person_ids, "技术负责人", system_id=project.id)
    await set_persons(db, SystemOwner, body.owner_person_ids, "系统负责人", system_id=project.id)
    await set_persons(
        db, SystemQaOwner, body.qa_owner_person_ids, "测试负责人", system_id=project.id
    )
    await db.commit()
    await db.refresh(project)
    out = system_to_out(
        project,
        body.tech_lead_person_ids,
        body.owner_person_ids,
        body.qa_owner_person_ids,
        can_edit=True,
    )
    if body.run_egm_bootstrap:
        # 项目已建成：投递失败不能让建项目失败，最多日志里留一笔
        try:
            await enqueue_project_egm_job(db, project, "bootstrap", admin)
            log.info("项目 %s 创建后自动投递 EGM 文档树", project.id)
        except HTTPException as e:
            log.warning("项目 %s 自动文档树跳过：%s", project.id, e.detail)
        except Exception:  # noqa: BLE001
            await db.rollback()
            log.exception("项目 %s 自动文档树投递失败", project.id)
    return out


@router.put("/{system_id}", response_model=SystemOut)
async def update_project(
    system_id: int,
    body: SystemUpd,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> SystemOut:
    if not await can_edit_system(db, me, system_id):
        raise HTTPException(403, "需要管理员或该系统负责人/技术负责人/测试负责人权限")
    project = await db.get(System, system_id)
    if not project:
        raise HTTPException(404, "系统不存在")
    data = body.model_dump(exclude_unset=True)
    if {"default_branch", "mr_target_branch", "dev_base_branch"} & set(data):
        effective_default = data.get("default_branch") or project.default_branch
        effective_target = data.get("mr_target_branch") or project.mr_target_branch
        effective_dev = (
            (data["dev_base_branch"] or "").strip() or None
            if "dev_base_branch" in data
            else project.dev_base_branch
        )
        await _validate_branch_config(
            db,
            group_id=project.group_id,
            gitlab_project_id=project.gitlab_project_id,
            default_branch=effective_default,
            mr_target_branch=effective_target,
            dev_base_branch=effective_dev,
        )
    for k in ("path", "name", "default_branch", "mr_target_branch"):
        if data.get(k):
            setattr(project, k, data[k])
    # AI 开发基准分支：省略 = 不动；空串 / null / 纯空白 = 清空回退 default_branch
    if "dev_base_branch" in data:
        project.dev_base_branch = (data["dev_base_branch"] or "").strip() or None
    if data.get("auto_deploy") is not None:
        project.auto_deploy = bool(data["auto_deploy"])
    if data.get("code_prefix"):
        project.code_prefix = data["code_prefix"].upper()
    if data.get("tech_lead_person_ids") is not None:
        await set_persons(db, SystemPM, data["tech_lead_person_ids"], "技术负责人", system_id=project.id)
    if data.get("owner_person_ids") is not None:
        await set_persons(db, SystemOwner, data["owner_person_ids"], "系统负责人", system_id=project.id)
    if data.get("qa_owner_person_ids") is not None:
        await set_persons(
            db, SystemQaOwner, data["qa_owner_person_ids"], "测试负责人", system_id=project.id
        )
    # 前缀两兄弟：显式非 None 才更新（空数组 = 清空配置，None = 不动）
    for k in (
        "audit_prefixes",
        "auto_approve_prefixes",
        "deploy_env_map",
        "deploy_refs",
        "am_team_id",
        "am_agent_id",
    ):
        if data.get(k) is not None:
            setattr(project, k, data[k])
    if "preview_config" in data:
        try:
            validate_preview_config(data["preview_config"])
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        project.preview_config = data["preview_config"]
    await db.commit()
    if data.get("auto_deploy") is False:
        # 立刻补历史已合入任务的虚拟部署，让工作台卡片与需求终态尽快恢复（幂等）
        from ..deploy import backfill_virtual_deploys

        try:
            await backfill_virtual_deploys(db, system_ids={project.id})
        except Exception:  # noqa: BLE001 兜底失败不能让开关保存失败，deploy_poll 还会重试
            await db.rollback()
            log.exception("系统 %s 关闭自动部署后补虚拟部署失败", project.id)
    return system_to_out(
        project,
        await person_ids(db, SystemPM, system_id=project.id),
        await person_ids(db, SystemOwner, system_id=project.id),
        await person_ids(db, SystemQaOwner, system_id=project.id),
        can_edit=await can_edit_system(db, me, project.id),
    )


@router.get("/{system_id}/gitlab-environments")
async def list_gitlab_environments(
    system_id: int,
    db: AsyncSession = Depends(get_db),
    _me: Person = Depends(current_person),
) -> list[str]:
    """读 GitLab 项目环境名，供「部署触发测试」的环境映射选择。"""
    project = await db.get(System, system_id)
    if not project:
        raise HTTPException(404, "系统不存在")
    group = await db.get(DevGroup, project.group_id)
    token = decrypt(get_settings().secret_key, group.gitlab_token_enc) if group else None
    if not group or not token:
        return []
    gl = GitlabClient(group.gitlab_base_url, token)
    try:
        async with client_ctx() as client:
            rows = await gl.list_environments(client, project.gitlab_project_id)
    except httpx.HTTPError as e:
        raise HTTPException(502, f"读取 GitLab 环境失败：{e}") from e
    return [r["name"] for r in rows if r.get("name")]


@router.get("/gitlab-refs")
async def list_gitlab_refs(
    group_id: int | None = None,
    gitlab_project_id: int | None = None,
    db: AsyncSession = Depends(get_db),
    _me: Person = Depends(current_person),
) -> dict:
    """列项目分支与 tag 供系统弹窗下拉；不可用时返回可读错误（空列表），弹窗仍可手输。"""
    def fail(error: str) -> dict:
        return {"branches": [], "tags": [], "error": error}

    if not group_id or not gitlab_project_id:
        return fail("请先选择研发组并填写 GitLab 项目 ID")
    group = await db.get(DevGroup, group_id)
    if not group:
        return fail("研发组不存在")
    token = decrypt(get_settings().secret_key, group.gitlab_token_enc) if group.gitlab_token_enc else None
    if not group.gitlab_base_url or not token:
        return fail("研发组未配置 GitLab")
    gl = GitlabClient(group.gitlab_base_url, token)
    try:
        async with client_ctx() as client:
            branches = await gl.list_branches(client, gitlab_project_id)
            tags = await gl.list_tags(client, gitlab_project_id)
    except httpx.HTTPError as e:
        return fail(f"读取 GitLab 分支失败：{e}")
    names = [b["name"] for b in branches if b.get("name")]
    seen = set(names)
    # 同名 branch 与 tag：执行链路按分支解析，下拉也不再重复列 tag
    tag_names = [t["name"] for t in tags if t.get("name") and t["name"] not in seen]
    return {"branches": names, "tags": tag_names, "error": None}


# ---------- EGM 项目级任务 ----------


def _report_out(r: EgmReport) -> dict:
    return {
        "id": r.id,
        "system_id": r.system_id,
        "kind": r.kind,
        "status": r.status,
        "report_md": r.report_md,
        "branch": r.branch,
        "mr_url": r.mr_url,
        "created_at": str(r.created_at) if r.created_at else None,
        "updated_at": str(r.updated_at) if r.updated_at else None,
    }


async def _require_egm_writer(db: AsyncSession, me: Person, system_id: int) -> None:
    if me.is_admin:
        return
    ids = await person_ids(db, SystemOwner, system_id=system_id) + await person_ids(
        db, SystemPM, system_id=system_id
    )
    if me.id not in ids:
        raise HTTPException(403, "只有系统负责人或技术负责人可操作")


@router.post("/{system_id}/egm-jobs", response_model=EgmReportOut)
async def create_egm_job(
    system_id: int,
    body: EgmJobIn,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    """项目级 EGM 任务：bootstrap 生成 README 树（推分支 + MR），drift 出设计-代码漂移报告。"""
    project = await db.get(System, system_id)
    if not project:
        raise HTTPException(404, "系统不存在")
    await _require_egm_writer(db, me, project.id)
    rep = await enqueue_project_egm_job(db, project, body.kind, me)
    return _report_out(rep)


async def enqueue_project_egm_job(
    db: AsyncSession, project: System, kind: str, person: Person | None = None
) -> EgmReport:
    """建报告并入队项目级 EGM 任务；手动按钮与每周自动漂移共用。

    person 为发起人：手动任务用发起人的 LLM / agent-memory key，自动任务不传（组 → 兜底）。
    """
    group = await db.get(DevGroup, project.group_id)
    token = decrypt(get_settings().secret_key, group.gitlab_token_enc)
    if not (group.gitlab_base_url and token):
        raise HTTPException(400, "研发组未配置 GitLab，EGM 系统级任务需要仓库")
    designs: list[dict] = []
    if kind == "drift":
        reqs = (
            await db.scalars(
                select(Requirement)
                .where(Requirement.system_id == project.id, Requirement.plan_md.is_not(None))
                .order_by(Requirement.id.desc())
                .limit(10)
            )
        ).all()
        if not reqs:
            raise HTTPException(400, "没有定稿方案，无法做设计-代码漂移对比")
        designs = [{"code": r.code, "content": r.plan_md} for r in reqs]

    env = build_claude_env(
        resolve_llm(person, group),
        team_id=project.am_team_id or group.am_team_id,
        agent_id=project.am_agent_id,
        user_key=am_user_key(person),
        conversation_id=gen_session_id(),
    )
    rep = EgmReport(system_id=project.id, kind=kind, status="running")
    db.add(rep)
    await db.flush()
    payload = {
        "system_id": project.id,
        "egm_job_id": rep.id,
        "kind": kind,
        "designs": designs,
        "git_http_url": f"{group.gitlab_base_url.rstrip('/')}/{project.path}.git",
        "default_branch": project.default_branch,
    }
    task = await enqueue(
        db,
        type="egm_job",
        payload=payload,
        secrets={"claude_env": env, "git_token": token},
        status="queued",
    )
    rep.runner_task_id = task.id
    await db.commit()
    return rep


async def egm_drift_sweep(db: AsyncSession) -> int:
    """每周自动漂移：近 30 天有定稿方案、7 天内没跑过 drift 的项目各投一次。"""
    if not get_settings().egm_auto_drift:
        return 0
    project_ids = (
        await db.scalars(
            select(Requirement.system_id)
            .where(
                Requirement.plan_md.is_not(None),
                Requirement.updated_at >= utcnow() - timedelta(days=30),
            )
            .distinct()
        )
    ).all()
    queued = 0
    for pid in project_ids:
        project = await db.get(System, pid)
        if not project:
            continue
        recent = await db.scalar(
            select(EgmReport.id)
            .where(
                EgmReport.system_id == pid,
                EgmReport.kind == "drift",
                EgmReport.created_at >= utcnow() - timedelta(days=7),
            )
            .limit(1)
        )
        if recent:
            continue
        try:
            await enqueue_project_egm_job(db, project, "drift")
            queued += 1
        except HTTPException as e:
            await db.rollback()
            log.info("项目 %s 自动漂移跳过：%s", pid, e.detail)
        except Exception:  # noqa: BLE001 单项目失败不拖垮整轮
            await db.rollback()
            log.exception("项目 %s 自动漂移投递失败", pid)
    return queued


@router.get("/{system_id}/egm-reports", response_model=list[EgmReportOut])
async def list_egm_reports(
    system_id: int,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> list[dict]:
    project = await db.get(System, system_id)
    if not project:
        raise HTTPException(404, "系统不存在")
    rows = (
        await db.scalars(
            select(EgmReport)
            .where(EgmReport.system_id == system_id)
            .order_by(EgmReport.id.desc())
        )
    ).all()
    return [_report_out(r) for r in rows]


@router.delete("/{system_id}/egm-reports/{report_id}")
async def delete_egm_report(
    system_id: int,
    report_id: int,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    """删一条报告：执行中的不能删（结果要回写），runner_task / GitLab 分支不动。"""
    project = await db.get(System, system_id)
    if not project:
        raise HTTPException(404, "系统不存在")
    await _require_egm_writer(db, me, system_id)
    rep = await db.get(EgmReport, report_id)
    if not rep or rep.system_id != system_id:
        raise HTTPException(404, "报告不存在")
    if rep.status == "running":
        raise HTTPException(409, "任务还在执行，结束后再删")
    await db.delete(rep)
    await db.commit()
    return {"ok": True}


@router.delete("/{system_id}/egm-reports")
async def clear_egm_reports(
    system_id: int,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    project = await db.get(System, system_id)
    if not project:
        raise HTTPException(404, "系统不存在")
    await _require_egm_writer(db, me, system_id)
    running = await db.scalar(
        select(EgmReport.id)
        .where(EgmReport.system_id == system_id, EgmReport.status == "running")
        .limit(1)
    )
    if running:
        raise HTTPException(409, "有任务还在执行，结束后再清空")
    rows = (await db.scalars(select(EgmReport).where(EgmReport.system_id == system_id))).all()
    for r in rows:
        await db.delete(r)
    await db.commit()
    return {"deleted": len(rows)}



# ---------- 系统定稿时间线 ----------

_PLAN_H1 = re.compile(r"^#\s+(.+?)\s*#*$")


def _timeline_iso(dt: datetime | None) -> str | None:
    """SQLite 读回的是 naive UTC；补上 UTC 再序列化，前端可按本地时区展示。"""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _timeline_sort_dt(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


_PLAN_MARKER_LINE = re.compile(r"<!--\s*vega:plan:(?:begin|end)\s*-->")


def _plan_display_content(content: str | None) -> str:
    """方案正文去掉 vega:plan 标记行，时间线只读预览不显示标记。"""
    return _PLAN_MARKER_LINE.sub("", content or "").strip()


def _plan_name(content: str | None, req: Requirement, version: int) -> str:
    """方案节点名取定稿方案正文的 H1；没有 H1 时退回「需求名 + 技术方案」。"""
    for line in (content or "").splitlines():
        m = _PLAN_H1.match(line.strip())
        if m:
            name = re.sub(r"[*_`]+", "", m.group(1)).strip()
            if name:
                return name
    return f"{req.title} 技术方案" if req.title else f"方案 v{version}"


async def _timeline_req_ids(db: AsyncSession, system_id: int) -> set[int]:
    """系统下（主仓或关联仓）的需求 id。"""
    rows = await db.scalars(
        select(Requirement.id).where(
            or_(
                Requirement.system_id == system_id,
                Requirement.id.in_(
                    select(RequirementSystem.requirement_id).where(
                        RequirementSystem.system_id == system_id
                    )
                ),
            )
        )
    )
    return set(rows.all())


async def _timeline_doc(db: AsyncSession, system_id: int, doc_id: int) -> RequirementDoc:
    project = await db.get(System, system_id)
    if not project:
        raise HTTPException(404, "系统不存在")
    doc = await db.get(RequirementDoc, doc_id)
    # 只开放该系统下已定稿的需求文档，不能借系统视角绕过需求详情权限读草稿
    if not doc or not doc.is_final:
        raise HTTPException(404, "文档不存在")
    if doc.requirement_id not in await _timeline_req_ids(db, system_id):
        raise HTTPException(404, "文档不存在")
    return doc


@router.get("/{system_id}/timeline")
async def system_timeline(
    system_id: int,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    """系统详情时间线：定稿需求文档与定稿方案各一个节点，按时间倒序。"""
    project = await db.get(System, system_id)
    if not project:
        raise HTTPException(404, "系统不存在")
    req_ids = await _timeline_req_ids(db, system_id)
    reqs = (
        {
            r.id: r
            for r in (
                await db.scalars(select(Requirement).where(Requirement.id.in_(req_ids)))
            ).all()
        }
        if req_ids
        else {}
    )
    events: list[dict] = []
    if req_ids:
        docs = (
            await db.scalars(
                select(RequirementDoc).where(
                    RequirementDoc.requirement_id.in_(req_ids),
                    RequirementDoc.is_final.is_(True),
                )
            )
        ).all()
        for d in docs:
            req = reqs.get(d.requirement_id)
            if not req:
                continue
            events.append(
                {
                    "_dt": d.created_at,
                    "id": f"doc-{d.id}",
                    "kind": "requirement",
                    "ref_id": d.id,
                    "name": req.title,
                    "version": d.version,
                    "time": _timeline_iso(d.created_at),
                    "requirement_id": req.id,
                    "requirement_code": req.code,
                    "requirement_title": req.title,
                    "filename": d.filename,
                }
            )
        plans = (
            await db.scalars(
                select(PlanVersion).where(
                    PlanVersion.requirement_id.in_(req_ids),
                    PlanVersion.is_final.is_(True),
                )
            )
        ).all()
        for v in plans:
            req = reqs.get(v.requirement_id)
            if not req:
                continue
            events.append(
                {
                    "_dt": v.created_at,
                    "id": f"plan-{v.id}",
                    "kind": "plan",
                    "ref_id": v.id,
                    "name": _plan_name(v.content, req, v.version),
                    "version": v.version,
                    "time": _timeline_iso(v.created_at),
                    "requirement_id": req.id,
                    "requirement_code": req.code,
                    "requirement_title": req.title,
                    "filename": None,
                }
            )
    events.sort(key=lambda e: (_timeline_sort_dt(e["_dt"]), e["id"]), reverse=True)
    for e in events:
        e.pop("_dt", None)
    return {
        "system": {
            "id": project.id,
            "name": project.name,
            "path": project.path,
            "code_prefix": project.code_prefix,
        },
        "events": events,
    }


@router.get("/{system_id}/timeline/doc/{doc_id}")
async def timeline_doc(
    system_id: int,
    doc_id: int,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    """系统时间线里打开定稿需求文档（只读）：文本格式回正文，docx 走 /download。"""
    doc = await _timeline_doc(db, system_id, doc_id)
    if doc.filename.lower().endswith((".md", ".markdown", ".txt")):
        content = doc.content.decode("utf-8", errors="replace")
    else:
        content = ""
    return {"id": doc.id, "filename": doc.filename, "version": doc.version, "content": content}


@router.get("/{system_id}/timeline/doc/{doc_id}/download")
async def timeline_doc_download(
    system_id: int,
    doc_id: int,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> Response:
    doc = await _timeline_doc(db, system_id, doc_id)
    from urllib.parse import quote

    return Response(
        doc.content,
        media_type="application/octet-stream",
        headers={"content-disposition": f"attachment; filename*=UTF-8''{quote(doc.filename)}"},
    )


@router.get("/{system_id}/timeline/plan/{version_id}")
async def timeline_plan(
    system_id: int,
    version_id: int,
    db: AsyncSession = Depends(get_db),
    me: Person = Depends(current_person),
) -> dict:
    """系统时间线里打开定稿方案文档（只读）。"""
    project = await db.get(System, system_id)
    if not project:
        raise HTTPException(404, "系统不存在")
    version = await db.get(PlanVersion, version_id)
    if (
        not version
        or not version.is_final
        or version.requirement_id not in await _timeline_req_ids(db, system_id)
    ):
        raise HTTPException(404, "方案版本不存在")
    return {"id": version.id, "version": version.version, "content": _plan_display_content(version.content)}

@router.delete("/{system_id}")
async def delete_project(
    system_id: int, db: AsyncSession = Depends(get_db), admin: Person = Depends(require_admin)
) -> dict:
    project = await db.get(System, system_id)
    if not project:
        raise HTTPException(404, "系统不存在")
    await db.delete(project)
    await db.commit()
    return {"ok": True}
