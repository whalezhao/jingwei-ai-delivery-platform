"""定时任务与事件处理的业务实现（APScheduler 与 webhook 共用）。"""

from __future__ import annotations

import logging
import os
import re
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import and_, delete, exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, selectinload

from . import octo
from .config import get_settings
from .crypto import decrypt
from .gitlab import GitlabClient, client_ctx
from .llm import resolve_llm
from .llm_client import LLMError, ask_llm
from .matching import run_matching
from .terminal import MR_CLOSED_MARK, mark_requirement_terminal
from .models import (
    CommitFile,
    DailyStat,
    DeployEvent,
    DevGroup,
    DevTask,
    FileStat,
    GitlabEvent,
    GitlabMember,
    GroupMember,
    GroupTechLead,
    MrReview,
    NotifyLog,
    System,
    SystemOwner,
    SystemPM,
    Person,
    PersonGitlabAccount,
    Project,
    Requirement,
    RunnerTask,
    utcnow,
)
from .bug_feedback import deploy_allowed_refs, mr_target_branch
from .notify import merge_mentions, notify, notify_project, project_owners
from .reports import build_code_report

log = logging.getLogger(__name__)

MR_BLOCK_DAYS = 3
MR_BLOCK_ESCALATE_DAYS = 7
MR_BLOCK_FINAL_DAYS = 10  # 项目负责人也没动静：升到技术负责人
MR_ESCALATE_HOURS = 12  # 任务 MR 无人处理：每 12h 升一级，3 级封顶
HOT_FILE_MAX_COMMITS = 200  # 每项目每天最多拉多少个提交的 diff（控制 GitLab 调用量）

# CI 环境/流程类失败（runner、网络、磁盘、通知脚本）：不调 LLM、不发群公告
CI_ENV_FAILURE_REASONS = frozenset(
    {
        "runner_system_failure",
        "stuck_or_timeout_failure",
        "api_failure",
        "runner_unsupported",
        "unknown_failure",
    }
)
CI_NOTIFY_NAME_WORDS = ("notify", "轻推", "qingtui")
# 规范门禁类 job：只卡格式/提交信息，失败不需要人介入
CI_LINT_NAME_WORDS = ("lint", "commit", "rule")
# 构建/测试/打包类 job：只有这类失败才值得 LLM 根因分析
CI_BUILD_TEST_NAME_WORDS = (
    "build",
    "compile",
    "test",
    "package",
    "e2e",
    "unit",
    "integration",
    "quality-gate",
)
CI_NOISE_TRACE_PATTERNS = (
    "packed-refs.lock",
    "could not resolve host",
    "no space left on device",
    "permission denied (publickey)",
    "context deadline exceeded",
    "runner lost",
    "job时间到",
    "job 时间到",
    "docker: error response",
    "temporary failure in name resolution",
    # Poseidon 触发构建脚本：只触发/轮询外部构建平台，真实原因在下游，不是代码问题
    "gitlab_poseidon_cicd",
)
CI_ALERT_DEDUP = timedelta(minutes=30)  # 同项目同分支的 ci_failed 告警窗口
CI_BRIDGE_MAX_DOWNSTREAM = 5  # 父流水线失败时最多下钻几个 failed bridge 的下游
# shortcut: 去重状态只在进程内，重启或多实例会失效；单实例部署够用，多实例需落库
_ci_alert_at: dict[tuple[int, str], datetime] = {}


def _gitlab(group: DevGroup) -> GitlabClient | None:
    token = decrypt(get_settings().secret_key, group.gitlab_token_enc)
    if not (group.gitlab_base_url and token):
        return None
    return GitlabClient(group.gitlab_base_url, token)


async def _link_persons(db: AsyncSession, model, **owner_filter) -> list[Person]:
    stmt = select(Person).join(model, model.person_id == Person.id)
    for k, v in owner_filter.items():
        stmt = stmt.where(getattr(model, k) == v)
    return list((await db.scalars(stmt)).all())


async def _group_tech_leads(db: AsyncSession, group: DevGroup) -> list[Person]:
    """研发组负责人：代码日报的 @ 对象，也是项目群汇报人。"""
    return await _link_persons(db, GroupTechLead, group_id=group.id)


async def _gitlab_identity_maps(
    db: AsyncSession, group: DevGroup
) -> tuple[dict[str, Person], dict[str, Person]]:
    """本组的 GitLab 身份 → 人：账号表优先，旧 person.gitlab_* 兜底。"""
    rows = (
        await db.execute(
            select(PersonGitlabAccount, Person)
            .join(Person, Person.id == PersonGitlabAccount.person_id)
            .join(GroupMember, GroupMember.person_id == Person.id)
            .where(GroupMember.group_id == group.id)
        )
    ).all()
    by_user = {a.username: p for a, p in rows}
    by_email = {a.email: p for a, p in rows if a.email}
    for p in (await db.scalars(select(Person))).all():
        if p.gitlab_username:
            by_user.setdefault(p.gitlab_username, p)
        if p.gitlab_email:
            by_email.setdefault(p.gitlab_email, p)
    return by_user, by_email


async def _tech_leads(db: AsyncSession, project: System, group: DevGroup) -> list[Person]:
    """技术负责人：项目级优先，没配落组级。"""
    return await _link_persons(db, SystemPM, system_id=project.id) or await _group_tech_leads(db, group)


async def _owner_targets(db: AsyncSession, project: System, group: DevGroup) -> list[Person]:
    """卡 MR 一级升级对象：系统负责人；没配就直接升到技术负责人。"""
    return await _link_persons(db, SystemOwner, system_id=project.id) or await _tech_leads(
        db, project, group
    )


async def scan_projects(db: AsyncSession, group: DevGroup) -> dict:
    """扫描有管理权的项目入库 + 自动配置 webhook（幂等）。"""
    gl = _gitlab(group)
    if not gl:
        return {"error": "研发组未配置 GitLab"}
    base = get_settings().api_url.rstrip("/")
    webhook_url = f"{base}/webhooks/gitlab"  # 全局单一地址，靠每组 secret 识别
    old_prefix = f"{webhook_url}/"  # 历史单组地址（/webhooks/gitlab/{id}），扫到就清掉
    added, hooks = 0, 0
    async with client_ctx() as client:
        projects = await gl.list_admin_projects(client)
        for p in projects:
            proj = await db.scalar(
                select(System).where(
                    System.group_id == group.id, System.gitlab_project_id == p["id"]
                )
            )
            if not proj:
                path = p.get("path_with_namespace") or p["path"]
                prefix = (p.get("path") or "PRJ")[:12].upper().replace("-", "_")
                db.add(
                    System(
                        group_id=group.id,
                        gitlab_project_id=p["id"],
                        path=path,
                        name=p.get("name") or path,
                        code_prefix=prefix,
                        default_branch=p.get("default_branch") or "master",
                    )
                )
                added += 1
        await db.commit()
        if group.auto_webhook and group.webhook_secret:
            events = ["push", "merge_request", "pipeline", "deployment"]
            for p in projects:
                if await gl.ensure_webhook(client, p["id"], webhook_url, group.webhook_secret, events):
                    hooks += 1
                for hook in await gl.list_webhooks(client, p["id"]):
                    if hook.get("url", "").startswith(old_prefix):
                        await gl.delete_webhook(client, p["id"], hook["id"])
    return {"projects_added": added, "webhooks_added": hooks}


async def _gitlab_project_members(db: AsyncSession, group: DevGroup) -> tuple[dict[str, dict], bool]:
    """本组所有项目的 GitLab 成员并集 {username: member}。

    第二个值表示「这次名单是否完整」：没配 GitLab / 有项目拉取失败时为 False，
    此时不能拿结果覆盖快照（否则一次网络抖动就把名单清空）。
    """
    gl = _gitlab(group)
    if not gl:
        return {}, False
    project_ids = list(
        (await db.scalars(select(System.gitlab_project_id).where(System.group_id == group.id))).all()
    )
    if not project_ids:
        return {}, True  # 本组确实没有项目 = 空名单，可以覆盖
    out: dict[str, dict] = {}
    ok = True
    try:
        async with client_ctx() as client:
            for pid in project_ids:
                try:
                    for m in await gl.list_project_members(client, pid):
                        if m.get("username"):
                            out.setdefault(m["username"], m)
                except Exception:  # noqa: BLE001 一个项目 403/404 不能把整组名单清空
                    ok = False
                    log.warning("gitlab members fetch failed for project %s", pid, exc_info=True)
    except Exception:  # noqa: BLE001 GitLab 拉不到不阻塞 octo 对配
        log.warning("gitlab members fetch failed for group %s", group.id, exc_info=True)
        return out, False
    return out, ok


async def _store_gitlab_members(db: AsyncSession, group: DevGroup, members: dict[str, dict]) -> None:
    """整组覆盖成员快照（不 commit，调用方统一提交）。"""
    await db.execute(delete(GitlabMember).where(GitlabMember.group_id == group.id))
    now = utcnow()
    for username, m in members.items():
        db.add(
            GitlabMember(
                group_id=group.id,
                username=username,
                name=m.get("name") or "",
                email=m.get("email") or "",
                synced_at=now,
            )
        )


async def refresh_gitlab_members(db: AsyncSession, group: DevGroup) -> tuple[dict[str, dict], bool]:
    """拉一次 GitLab 名单并覆盖快照；ok=False 时保留旧快照。"""
    members, ok = await _gitlab_project_members(db, group)
    if ok:
        await _store_gitlab_members(db, group, members)
        await db.commit()
    return members, ok


async def _sync_gitlab_people(db: AsyncSession, group: DevGroup) -> tuple[int, int]:
    """GitLab 成员名单是研发身份的权威来源：按 (GitLab 实例, username) 建档并挂本组。

    同一个人的多个 GitLab 账号落在 person_gitlab_account；Person 本身不再存唯一
    gitlab_username。账号先按 (base_url, username) 找，找不到再看旧字段；
    都找不到才新建 Person。成员加入本组时若还没选定账号，自动绑上本组这份身份。
    """
    members, ok = await _gitlab_project_members(db, group)
    if ok:
        await _store_gitlab_members(db, group, members)  # 每次成功的拉取都整组覆盖快照
    if not members:
        if ok:
            await db.commit()
        return 0, 0
    base = (group.gitlab_base_url or "").rstrip("/")
    accounts = {
        a.username: a
        for a in (
            await db.scalars(
                select(PersonGitlabAccount).where(
                    PersonGitlabAccount.base_url == base,
                    PersonGitlabAccount.username.in_(list(members)),
                )
            )
        ).all()
    } if base else {}
    legacy = {
        p.gitlab_username: p
        for p in (
            await db.scalars(select(Person).where(Person.gitlab_username.in_(list(members))))
        ).all()
    }
    in_group = set(
        (await db.scalars(select(GroupMember.person_id).where(GroupMember.group_id == group.id))).all()
    )
    created = merged = 0
    for username, m in members.items():
        acc = accounts.get(username)
        person = await db.get(Person, acc.person_id) if acc else None
        if not person and username in legacy:
            person = legacy[username]
            merged += 1
        if not person and m.get("name"):
            # 同人合并：仅「唯一精确同名且既无账号也无旧 gitlab_username」才复用；
            # 同名歧义/昵称改名的的不自动猜，留给成员抽屉的人工绑定
            person_ids = set(
                (await db.scalars(select(PersonGitlabAccount.person_id))).all()
            )
            cands = [
                p
                for p in (
                    await db.scalars(
                        select(Person).where(
                            Person.gitlab_username.is_(None), Person.name == m["name"]
                        )
                    )
                ).all()
                if p.id not in person_ids
            ]
            if len(cands) == 1:
                person = cands[0]
                merged += 1
        if not person:
            person = Person(name=m.get("name") or username)
            db.add(person)
            await db.flush()
            created += 1
        if not acc and base:
            acc = PersonGitlabAccount(
                person_id=person.id,
                base_url=base,
                username=username,
                name=m.get("name") or "",
                email=m.get("email") or "",
            )
            db.add(acc)
            await db.flush()
            accounts[username] = acc
        if person.id not in in_group:
            # 同上：GitLab 用户名不是 agent-memory 的专家 id，存进去只会让
            # proxy 判 mismatch 弹表单。专家由人员在 Vega 里显式选。
            db.add(GroupMember(group_id=group.id, person_id=person.id, gitlab_account_id=acc.id if acc else None))
            in_group.add(person.id)
        else:
            gm = await db.scalar(
                select(GroupMember).where(
                    GroupMember.group_id == group.id, GroupMember.person_id == person.id
                )
            )
            if gm and not gm.gitlab_account_id and acc:
                gm.gitlab_account_id = acc.id
    if created or merged or ok:
        await db.commit()
    return created, merged


async def sync_members_and_match(db: AsyncSession, group: DevGroup) -> dict:
    """三方对配：经纬AI研发交付平台用户（手工 + GitLab 建档）↔ GitLab 账号（权威身份）↔ octo 群成员（仅人类，bot 已滤）。
    对配后群里仍未被认领的人自动建档兜底。"""
    members, m_err = await octo.agroup_members_ex(
        group.octo_group_no or "",
        token=decrypt(get_settings().secret_key, group.octo_bot_token_enc),
    )
    if not members:
        return {"error": m_err or "群成员为空"}

    gitlab_created, gitlab_merged = await _sync_gitlab_people(db, group)

    async def load_gm_rows() -> list[GroupMember]:
        return list(
            (
                await db.scalars(
                    select(GroupMember)
                    .where(GroupMember.group_id == group.id)
                    .options(selectinload(GroupMember.person))
                )
            ).all()
        )

    gm_rows = await load_gm_rows()
    # 昵称回显（无论是否匹配上）
    by_uid = {gm.octo_uid: gm for gm in gm_rows if gm.octo_uid}
    for uid, nickname in members.items():
        if uid in by_uid:
            by_uid[uid].octo_nickname = nickname

    stats = await run_matching(db, group, gm_rows, members)

    # octo 兜底建档：对配跑完后群里还没被任何成员认领的人（bot 已在 octo 解析层滤掉），
    # 直接建 Person 并锁定绑定。放在对配之后，避免和 GitLab 建档/自动对配抢同一个人。
    gm_rows = await load_gm_rows()
    by_uid = {gm.octo_uid for gm in gm_rows if gm.octo_uid}
    known = {
        p.octo_uid: p
        for p in (await db.scalars(select(Person).where(Person.octo_uid.in_(list(members))))).all()
    }
    in_group = {gm.person_id for gm in gm_rows}
    octo_created = 0
    for uid, nickname in members.items():
        if uid in by_uid:
            continue
        person = known.get(uid)
        if not person:
            person = Person(name=nickname, octo_uid=uid)
            db.add(person)
            await db.flush()
            octo_created += 1
        if person.id in in_group:
            continue
        db.add(
            GroupMember(
                group_id=group.id,
                person_id=person.id,
                octo_uid=uid,
                octo_nickname=nickname,
                match_status="manual",
                match_confidence=1.0,
                match_reason="群成员自动建档",
                manual_lock=True,
            )
        )
        in_group.add(person.id)
    if octo_created:
        await db.commit()

    stats["gitlab_created"] = gitlab_created
    stats["gitlab_merged"] = gitlab_merged
    stats["octo_created"] = octo_created
    return stats


def _diff_lines(diff: str) -> tuple[int, int]:
    """13.12 的 commit diff 不带每文件增删行，自己数 +/-（跳过文件头三行标记）。"""
    add = sum(1 for ln in diff.splitlines() if ln.startswith("+") and not ln.startswith("+++"))
    dele = sum(1 for ln in diff.splitlines() if ln.startswith("-") and not ln.startswith("---"))
    return add, dele


async def collect_day(
    db: AsyncSession, group: DevGroup, day: date, system_id: int | None = None
) -> dict:
    """采集某天 项目×提交人 / 项目×文件 统计入库，不推送报表（每日任务与补数据共用）。"""
    gl = _gitlab(group)
    if not gl:
        return {"error": "研发组未配置 GitLab"}
    since = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    until = since + timedelta(days=1)
    q = select(System).where(System.group_id == group.id)
    if system_id:
        q = q.where(System.id == system_id)
    projects = list((await db.scalars(q)).all())
    agg: dict[tuple[int, str], dict] = {}
    files: dict[tuple[int, str], dict] = {}
    async with client_ctx() as client:
        from .gitlab import gather_concurrently

        results = await gather_concurrently(
            [
                lambda pid=p.gitlab_project_id: gl.project_commits(client, pid, since=since, until=until)
                for p in projects
            ]
        )
        # 热点文件：逐提交拉 diff，每项目每天封顶 HOT_FILE_MAX_COMMITS 个提交
        targets = [
            (proj, c)
            for proj, commits in zip(projects, results)
            for c in (commits or [])[:HOT_FILE_MAX_COMMITS]
        ]
        diffs = await gather_concurrently(
            [lambda p=proj, c=c: gl.commit_diff(client, p.gitlab_project_id, c["id"]) for proj, c in targets]
        )
    names: dict[str, str] = {}  # author_email → 提交人姓名（git 身份邮箱五花八门，姓名才靠得住）
    for proj, commits in zip(projects, results):
        for c in commits or []:
            author = c.get("author_email") or c.get("author_name") or "unknown"
            names.setdefault(author, c.get("author_name") or "")
            key = (proj.id, author)
            slot = agg.setdefault(key, {"commits": 0, "additions": 0, "deletions": 0})
            slot["commits"] += 1
            stats = c.get("stats") or {}
            slot["additions"] += stats.get("additions") or 0
            slot["deletions"] += stats.get("deletions") or 0
    commit_rows: dict[tuple[int, str, str], CommitFile] = {}
    for (proj, c), diff in zip(targets, diffs):
        raw = (c.get("message") or "").strip()
        msg = raw.splitlines()[0][:200] if raw else ""  # 只留首行：风险里当一句话用
        author = c.get("author_email") or c.get("author_name") or ""
        for f in diff or []:
            path = f.get("new_path") or f.get("old_path")
            if not path:
                continue
            add, dele = _diff_lines(f.get("diff") or "")
            slot = files.setdefault((proj.id, path), {"commits": 0, "additions": 0, "deletions": 0})
            slot["commits"] += 1
            slot["additions"] += add
            slot["deletions"] += dele
            commit_rows[(proj.id, c["id"], path)] = CommitFile(
                group_id=group.id,
                stat_date=day,
                system_id=proj.id,
                path=path,
                sha=c["id"],
                author=author,
                message=msg,
                additions=add,
                deletions=dele,
            )

    # 人员匹配：邮箱整串 → GitLab 账号 → 邮箱前缀（工号@域名 最常见）→ 提交人姓名（重名不猜）
    people = list((await db.scalars(select(Person))).all())
    # 本人名下的 GitLab 身份按账号表匹配；旧字段只作兜底
    acct_rows = (
        await db.execute(
            select(PersonGitlabAccount, Person)
            .join(Person, Person.id == PersonGitlabAccount.person_id)
            .join(GroupMember, GroupMember.person_id == Person.id)
            .where(GroupMember.group_id == group.id)
        )
    ).all()
    by_email = {a.email.lower(): p for a, p in acct_rows if a.email}
    by_username = {a.username.lower(): p for a, p in acct_rows}
    for p in people:
        if p.gitlab_email:
            by_email.setdefault(p.gitlab_email.lower(), p)
        if p.gitlab_username:
            by_username.setdefault(p.gitlab_username.lower(), p)
    name_count = Counter(p.name for p in people)
    by_name = {p.name: p for p in people if name_count[p.name] == 1}
    # 重跑同一天（补数据/重发日报）先清旧行，唯一约束才不会炸
    for model in (DailyStat, FileStat, CommitFile):
        await db.execute(
            model.__table__.delete().where(model.group_id == group.id, model.stat_date == day)
        )
    for (system_id, author), s in agg.items():
        key = author.strip().lower()
        person = (
            by_email.get(key)
            or by_username.get(key)
            or by_username.get(key.split("@")[0])
            or by_name.get((names.get(author) or "").strip())
        )
        db.add(
            DailyStat(
                group_id=group.id,
                stat_date=day,
                system_id=system_id,
                person_id=person.id if person else None,
                gitlab_author=author,
                commits=s["commits"],
                additions=s["additions"],
                deletions=s["deletions"],
            )
        )
    for (system_id, path), s in files.items():
        db.add(FileStat(group_id=group.id, stat_date=day, system_id=system_id, path=path, **s))
    db.add_all(commit_rows.values())
    await db.commit()
    return {"rows": len(agg), "files": len(files), "projects": len(projects)}


async def daily_commit_stats(db: AsyncSession, group: DevGroup, day: date | None = None) -> dict:
    """昨日 项目×提交人 / 项目×文件 统计入库 + 群内代码日报（@ 组技术负责人）。"""
    day = day or (datetime.now(timezone.utc) - timedelta(days=1)).date()
    res = await collect_day(db, group, day)
    if "error" in res:
        return res
    text = await build_code_report(db, group, day, day, "daily")
    leads = await _group_tech_leads(db, group)
    await notify(db, group, text, reason="code_report_daily", mention=leads)
    return {**res, "leads": len(leads)}


_DIGEST_TZ = ZoneInfo("Asia/Shanghai")
_DIGEST_PENDING_DAYS = 7
_DIGEST_MAX_PER_SECTION = 15
_DIGEST_MAX_MENTIONS = 20


def _mr_ref(project: System, mr: dict) -> str:
    """展示用的稳定 MR 标识：仓储路径 + iid。"""
    return f"{project.path} !{mr['iid']}"


def _mr_time(mr: dict, key: str) -> datetime | None:
    raw = mr.get(key)
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def _mr_person(
    by_user: dict[str, Person], by_email: dict[str, Person], mr: dict
) -> tuple[Person | None, str]:
    """MR 的 @ 对象：指派人优先，退作者；返回 (人, 展示名)。"""
    assignee = mr.get("assignee") or {}
    author = mr.get("author") or {}
    person = (
        by_user.get(assignee.get("username"))
        or by_email.get(assignee.get("email"))
        or by_user.get(author.get("username"))
        or by_email.get(author.get("email"))
    )
    who = assignee.get("name") or author.get("name") or (person.name if person else "?")
    return person, who


def _digest_who(persons: list[Person], fallback: str) -> str:
    """行内展示的 @ 名字：升级对象优先，一个都没配就退回 MR 作者/指派人。"""
    return "、".join(p.name for p in persons) or fallback


async def blocked_mr_digest(db: AsyncSession, group: DevGroup) -> dict:
    """每天 09:00 的「待你处理」汇总：五节按严重度排列，全组只发一条。

    每条 MR 只进最严重的一节：超 10 天 > 超 7 天 > 超 3 天 > 近 7 天待评审 > 昨天新增。
    """
    gl = _gitlab(group)
    if not gl:
        return {"error": "研发组未配置 GitLab"}
    projects = list((await db.scalars(select(System).where(System.group_id == group.id))).all())
    now = utcnow()
    block_cutoff = now - timedelta(days=MR_BLOCK_DAYS)
    escalate_cutoff = now - timedelta(days=MR_BLOCK_ESCALATE_DAYS)
    final_cutoff = now - timedelta(days=MR_BLOCK_FINAL_DAYS)
    pending_cutoff = now - timedelta(days=_DIGEST_PENDING_DAYS)
    today = now.astimezone(_DIGEST_TZ).date()
    yesterday_start = datetime.combine(today - timedelta(days=1), time.min, tzinfo=_DIGEST_TZ)
    yesterday_end = yesterday_start + timedelta(days=1)
    by_user, by_email = await _gitlab_identity_maps(db, group)
    # (排序时间, 行文本, @ 对象)；五节顺序即严重度
    final: list[tuple[datetime, str, list[Person]]] = []
    escalated: list[tuple[datetime, str, list[Person]]] = []
    blocked: list[tuple[datetime, str, list[Person]]] = []
    pending: list[tuple[datetime, str, list[Person]]] = []
    fresh: list[tuple[datetime, str, list[Person]]] = []
    failed_projects: list[str] = []
    async with client_ctx() as client:
        for proj in projects:
            leads = await _tech_leads(db, proj, group)
            owners = await _link_persons(db, SystemOwner, system_id=proj.id)
            try:
                # WIP MR 还没进入评审，不算待办
                mrs = await gl.list_merge_requests(
                    client, proj.gitlab_project_id, state="opened", wip="no"
                )
            except Exception as exc:  # noqa: BLE001 单项目拉取失败不拖垮整组汇总
                log.warning(
                    "blocked_mr_digest group=%s project=%s fetch failed: %s",
                    group.name,
                    proj.path,
                    exc,
                    exc_info=True,
                )
                failed_projects.append(proj.path)
                continue
            for mr in mrs:
                created = _mr_time(mr, "created_at")
                updated = _mr_time(mr, "updated_at")
                if not created or not updated:
                    continue
                person, who = _mr_person(by_user, by_email, mr)
                fallback = [person] if person else []
                lead_targets = leads or fallback
                owner_targets = owners or fallback
                ref = f"{_mr_ref(proj, mr)}《{mr['title']}》"
                if updated <= final_cutoff:
                    days = int((now - updated).total_seconds() // 86400)
                    final.append(
                        (updated, f"{ref}· {days} 天 · @{_digest_who(leads, who)}", lead_targets)
                    )
                elif updated <= escalate_cutoff:
                    days = int((now - updated).total_seconds() // 86400)
                    escalated.append(
                        (updated, f"{ref}· {days} 天 · @{_digest_who(owners, who)}", owner_targets)
                    )
                elif updated <= block_cutoff:
                    days = int((now - updated).total_seconds() // 86400)
                    blocked.append((updated, f"{ref}· {days} 天 · @{who}", fallback))
                elif yesterday_start <= created < yesterday_end:
                    # 昨天新增单独成节，避免和「近 7 天待评审」重复列同一条
                    days = (today - created.astimezone(_DIGEST_TZ).date()).days
                    fresh.append((created, f"{ref}· {days} 天 · @{who}", fallback))
                elif created >= pending_cutoff:
                    days = (today - created.astimezone(_DIGEST_TZ).date()).days
                    pending.append((created, f"{ref}· {days} 天 · @{who}", fallback))
    if projects and len(failed_projects) == len(projects):
        log.warning(
            "blocked_mr_digest group=%s: all %s project(s) failed to fetch",
            group.name,
            len(failed_projects),
        )
        return {"error": f"GitLab 拉取全部失败（{len(failed_projects)} 个项目）"}
    for rows in (final, escalated, blocked):
        rows.sort(key=lambda row: row[0])  # 最久没动的在前
    pending = sorted(pending, key=lambda row: row[0], reverse=True)[:_DIGEST_MAX_PER_SECTION]
    fresh = sorted(fresh, key=lambda row: row[0], reverse=True)[:_DIGEST_MAX_PER_SECTION]
    sections = (
        ("🚨 超 10 天 · 技术负责人兜底", final),
        ("⚠️ 超 7 天 · 系统负责人", escalated),
        ("⏳ 超 3 天 · 待处理", blocked),
        ("👀 待评审 MR", pending),
        ("🆕 昨天新增 MR", fresh),
    )
    items = [row for _, rows in sections for row in rows]
    if failed_projects and not items:
        log.warning(
            "blocked_mr_digest group=%s: partial fetch failure with no items, failed=%s",
            group.name,
            failed_projects,
        )
        return {"error": f"GitLab 部分项目拉取失败且暂无待办：{'、'.join(failed_projects)}"}
    if not items:
        log.info("mr digest skip group=%s: nothing todo", group.name)
        return {"notified": 0, "items": 0}
    lines = [f"📋 待你处理（{len(items)}）"]
    for title, rows in sections:
        if not rows:
            continue
        lines.append("")
        lines.append(f"{title}（{len(rows)}）")
        lines.extend(line for _, line, _ in rows)
    if failed_projects:
        lines.append("")
        lines.append(f"⚠️ 以下项目暂时拉取失败，本次未纳入：{'、'.join(failed_projects)}")
    mention = merge_mentions(*[p for _, _, persons in items for p in persons])[:_DIGEST_MAX_MENTIONS]
    await notify(db, group, "\n".join(lines), reason="mr_blocked_digest", mention=mention)
    if final and group.project_id:
        project = await db.get(Project, group.project_id)
        if project:
            # 满 10 天仍未推进：汇总一条到项目群（群里是各研发组负责人）
            body = "\n".join(line for _, line, _ in final)
            await notify_project(
                db,
                project,
                f"📣 项目级提醒：研发组「{group.name}」有 {len(final)} 条 MR 超 10 天无动态\n{body}",
                reason="mr_blocked_digest",
                mention=await _group_tech_leads(db, group),
                source_group=group,
            )
    return {"notified": 1, "items": len(items)}


async def review_head_mismatch(
    db: AsyncSession, system_id: int, mr_iid: int | None, merged_sha: str | None
) -> str | None:
    """合并时校验：这次合入的 head 是否就是被初审通过的那次提交。

    评审后追加一个 commit 再合并 = 评审被绕过（LoopForge 的 mr gate 就是干这个）。
    返回被批准的那个 sha（用于告警），没有可判断的评审时返回 None。
    """
    if not mr_iid or not merged_sha:
        return None
    rows = list(
        (
            await db.scalars(
                select(MrReview)
                .where(MrReview.system_id == system_id, MrReview.mr_iid == mr_iid)
                .order_by(MrReview.id.desc())
            )
        ).all()
    )
    approved = [row for row in rows if row.verdict == "approve"]
    if not approved:
        return None
    if any(row.head_sha == merged_sha for row in approved):
        return None
    return approved[0].head_sha


async def notify_review_mismatch(
    db: AsyncSession,
    group: DevGroup,
    req: Requirement,
    task: DevTask,
    approved_sha: str,
    merged_sha: str | None,
) -> None:
    """评审过的提交和真正合入的不是同一个：必须有人知道。"""
    owners = await project_owners(db, task.system_id or req.system_id)
    await notify(
        db,
        group,
        f"⚠️ {req.code}《{req.title}》合入的提交不是评审通过的那次\n"
        f"评审通过：{approved_sha[:8]} · 实际合入：{(merged_sha or '?')[:8]}\n"
        f"任务 {task.code}；请确认评审是否被追加提交绕过。",
        reason="review_sha_mismatch",
        mention=merge_mentions(*owners),
    )


async def mr_review_backfill(db: AsyncSession) -> dict:
    """兜底补评审：MR 已建、但没进过 AI 初审的，补一次入队。

    webhook 是唯一入口，一旦 GitLab 那边的地址/token 不对（改了 ngrok 域名、
    换了 secret），事件全部 403，MR 就永远停在「待评审」而且没人知道为什么。
    这里按任务状态轮询兜底，逻辑复用 webhook 的同一段判定，不另写一套。
    """
    from .routers.webhooks import _enqueue_mr_review_if_needed

    cutoff = utcnow() - timedelta(minutes=10)  # 给 webhook 留出正常到达的时间
    rows = (
        await db.execute(
            select(DevTask, System, DevGroup)
            .join(Requirement, DevTask.requirement_id == Requirement.id)
            .join(System, func.coalesce(DevTask.system_id, Requirement.system_id) == System.id)
            .join(DevGroup, System.group_id == DevGroup.id)
            .where(
                DevTask.status == "mr_created",
                DevTask.mr_iid.is_not(None),
                DevTask.updated_at < cutoff,
            )
        )
    ).all()
    filled = 0
    skipped = 0
    for task, project, group in rows:
        if not project.audit_prefixes:
            skipped += 1
            log.info(
                "mr_review_backfill skip task=%s mr=!%s: project %s 未配置 audit_prefixes",
                task.code,
                task.mr_iid,
                project.path,
            )
            continue
        row = await db.scalar(
            select(MrReview).where(
                MrReview.system_id == project.id, MrReview.mr_iid == task.mr_iid
            )
        )
        if row:
            # 只补「从没审过」或「上次失败且已过半小时」的：失败的会由 enqueue 重置成 pending，
            # 避免每 10 分钟对着同一个坏环境反复重试
            if row.verdict != "failed":
                skipped += 1
                log.info(
                    "mr_review_backfill skip task=%s mr=!%s: 已有评审结论 %s",
                    task.code,
                    task.mr_iid,
                    row.verdict,
                )
                continue
            if row.updated_at and (utcnow() - row.updated_at).total_seconds() < 1800:
                skipped += 1
                log.info(
                    "mr_review_backfill skip task=%s mr=!%s: 上次失败未满 30 分钟",
                    task.code,
                    task.mr_iid,
                )
                continue
        reason = await _enqueue_mr_review_if_needed(
            group.id, project.gitlab_project_id, {"object_attributes": {"iid": task.mr_iid}}
        )
        if reason:
            skipped += 1
            log.info(
                "mr_review_backfill skip task=%s mr=!%s: %s",
                task.code,
                task.mr_iid,
                reason,
            )
        else:
            filled += 1
    return {"backfilled": filled, "skipped": skipped}


PENDING_DISPATCH_BATCH = 50
# 可恢复失败（网络/权限/超时）自动重试：最多 3 次，间隔 10/20/40 分钟
FAILED_RETRY_MAX = 3
FAILED_RETRY_BASE_MINUTES = 10
FAILED_RETRY_BATCH = 50
# 开发任务长时间 pending/queued 未派发告警：阈值（分钟）可用环境变量 PENDING_ALERT_MINUTES 覆盖
PENDING_ALERT_MINUTES_DEFAULT = 30
PENDING_ALERT_DEDUP_HOURS = 24

_RETRYABLE_HINTS = (
    "git fetch",
    "git clone",
    "could not resolve host",
    "connection refused",
    "connection reset",
    "connection timed out",
    "connection error",
    "all connection attempts failed",
    "network is unreachable",
    "no route to host",
    "name or service not known",
    "getaddrinfo failed",
    "temporary failure in name resolution",
    "server disconnected",
    "remote disconnected",
    "broken pipe",
    "readerror",
    "writeerror",
    "connecterror",
    "readtimeout",
    "pooltimeout",
    "server error",
    "operation timed out",
    "timed out",
    "timeout",
    "超时",
    "runner 重启",
    "not allowed",
    "permission",
    "unauthorized",
    "forbidden",
    "not found",
    "unable to access",
    "rpc failed",
    "early eof",
    "remote end hung up",
    "ssl",
    "tls",
    "无权限",
    "权限",
    "401",
    "403",
    "404",
    "429",
    "500",
    "502",
    "503",
    "504",
)
_NON_RETRYABLE_HINTS = (
    "claude -p 退出码",
    "claude 执行完但分支上没有新提交",
    "自动 rebase 出现冲突",
    "研发组 gitlab 配置缺失",
)
# 建 MR 的 4xx 是确定性失败（权限/参数/冲突），SQL 预筛也直接排除；
# 网络/超时/5xx 仍走自动重试（is_retryable_dev_error 内单独判定）。
_SQL_NON_RETRYABLE_HINTS = (
    *_NON_RETRYABLE_HINTS,
    "mr 创建失败：4",
    "mr 创建失败：client error",
)
_MR_CREATE_FAIL_MARK = "mr 创建失败"
_MR_CREATE_DETERMINISTIC_HINTS = (
    "client error",
    "bad request",
    "unauthorized",
    "forbidden",
    "not found",
    "conflict",
    "unprocessable",
    "method not allowed",
)
_HTTP_STATUS_RE = re.compile(
    r"(?:client error|server error|http(?: error)?)\s*['\"]?:?\s*(\d{3})\b"
    r"|[:：]\s*(\d{3})\b"
)


_TERMINAL_REQ_STATUSES = ("pool", "archived", "online")
_TASK_RESULT_STATUSES = ("mr_created", "reviewing", "cicd")


def _dispatch_guard_conds() -> tuple:
    """自动派发门禁（pending 补派与 failed 重试扫描、单任务派发共用）：
    - 需求回池/归档/已上线：不再自动派发；
    - 同仓已有更高返工轮任务：旧轮次不再派发；
    - 同仓同轮已有合并/MR 结果，且结果时间不早于候选任务创建时间：旧失败任务不再重试，
      避免重复 MR（结果早于创建时间的手工追加任务不受影响）。
    """
    sib = aliased(DevTask)
    sib_req = aliased(Requirement)
    sibling_rows = (
        select(sib.id)
        .join(sib_req, sib.requirement_id == sib_req.id)
        .where(
            sib.requirement_id == DevTask.requirement_id,
            sib.id != DevTask.id,
            func.coalesce(sib.system_id, sib_req.system_id)
            == func.coalesce(DevTask.system_id, Requirement.system_id),
        )
    )
    higher_round = exists(
        sibling_rows.where(sib.rework_round > func.coalesce(DevTask.rework_round, 0))
    )
    has_result = exists(
        sibling_rows.where(
            sib.rework_round >= func.coalesce(DevTask.rework_round, 0),
            or_(
                sib.merged_at.is_not(None),
                sib.status.in_(_TASK_RESULT_STATUSES),
                and_(
                    sib.status == "done",
                    or_(sib.error.is_(None), ~sib.error.startswith(MR_CLOSED_MARK)),
                ),
            ),
            func.coalesce(sib.merged_at, sib.updated_at, sib.created_at)
            >= DevTask.created_at,
        )
    )
    return (
        Requirement.status.notin_(_TERMINAL_REQ_STATUSES),
        ~higher_round,
        ~has_result,
    )


def is_retryable_dev_error(error: str | None) -> bool:
    """失败原因是否属于可自动重试的临时故障（git fetch/clone、权限、网络、超时、runner 重启中断）。

    建 MR 失败单独判定：网络/超时/5xx 是瞬时故障可重试；4xx（权限/参数/冲突）确定性失败不重试。
    """
    if not error:
        return False
    low = error.lower()
    if _MR_CREATE_FAIL_MARK in low:
        m = _HTTP_STATUS_RE.search(low)
        if m:
            code = m.group(1) or m.group(2)
            return code.startswith("5")
        if any(h in low for h in _MR_CREATE_DETERMINISTIC_HINTS):
            return False
        return any(h in low for h in _RETRYABLE_HINTS)
    if any(h in low for h in _NON_RETRYABLE_HINTS):
        return False
    return any(h in low for h in _RETRYABLE_HINTS)


async def _claim_dev_task(
    db: AsyncSession, task_id: int, from_status: str, *, inc_retry: bool = False
) -> bool:
    """原子认领待派发任务（条件 UPDATE 标 queued）；不 commit，让 enqueue() 的提交
    与认领同事务，异常 rollback 会一并撤销。抢不到说明已被其他扫描/流程处理。"""
    stmt = update(DevTask).where(DevTask.id == task_id, DevTask.status == from_status)
    values: dict = {"status": "queued", "updated_at": utcnow()}
    if inc_retry:
        stmt = stmt.where(DevTask.retry_count < FAILED_RETRY_MAX)
        values["retry_count"] = DevTask.retry_count + 1
    result = await db.execute(
        stmt.values(**values).execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


async def _release_dev_task(
    db: AsyncSession, task_id: int, to_status: str, *, dec_retry: bool = False
) -> None:
    """enqueue 因缺凭证早退时撤销认领；不用 rollback，避免把调用方持有的 ORM 对象全部过期。"""
    values: dict = {"status": to_status, "updated_at": utcnow()}
    if dec_retry:
        values["retry_count"] = DevTask.retry_count - 1
    await db.execute(
        update(DevTask)
        .where(DevTask.id == task_id)
        .values(**values)
        .execution_options(synchronize_session=False)
    )


async def _dispatch_dev_task(
    db: AsyncSession,
    task_id: int,
    *,
    from_status: str,
    inc_retry: bool = False,
    resume: bool = False,
) -> str:
    """单任务派发：返回 succeeded / failed / skipped；单任务异常不拖垮整批。

    resume=True 透传到 runner payload：保留现有 worktree 进度继续跑（runner 重启续跑）。
    """
    from .routers.tasks import enqueue_dev_task

    task = await db.get(DevTask, task_id)
    if not task or task.status != from_status:
        return "skipped"  # rollback 后状态可能已被其它流程改动
    req = await db.get(Requirement, task.requirement_id)
    if not req:
        return "skipped"
    allowed = await db.scalar(
        select(DevTask.id)
        .join(Requirement, DevTask.requirement_id == Requirement.id)
        .where(DevTask.id == task_id, *_dispatch_guard_conds())
    )
    if allowed is None:
        return "skipped"
    project = await db.get(System, task.system_id or req.system_id)
    group = await db.get(DevGroup, project.group_id) if project else None
    creator = await db.get(Person, task.creator_id)
    if not project or not group or not creator:
        task.dispatch_error = "任务关联的项目、研发组或创建人不存在"
        await db.commit()
        return "failed"
    try:
        if not await _claim_dev_task(db, task_id, from_status, inc_retry=inc_retry):
            return "skipped"
        _branch, err = await enqueue_dev_task(db, task, req, project, group, resume=resume)
        if err:
            await _release_dev_task(db, task_id, from_status, dec_retry=inc_retry)
            task.dispatch_error = err
            await db.commit()
            return "failed"
        await db.commit()
        return "succeeded"
    except Exception:  # noqa: BLE001 单任务失败不拖垮整批
        log.exception("dispatch_dev_task %s failed", task_id)
        await db.rollback()
        return "failed"


async def dispatch_pending_tasks(db: AsyncSession) -> dict:
    """定时补派：
    - pending：凭证补齐后重新走 enqueue_dev_task；
    - failed：可恢复失败（git fetch/clone/权限/网络/超时）按退避间隔自动重试，最多
      FAILED_RETRY_MAX 次，耗尽后保持 failed 并在 error 里保留原因。
    需求不存在或已回池/归档的跳过；进行中的任务不重跑；原子认领防并发重复入队。
    """
    pending_ids = list(
        (
            await db.scalars(
                select(DevTask.id)
                .join(Requirement, DevTask.requirement_id == Requirement.id)
                .where(
                    DevTask.status == "pending",
                    *_dispatch_guard_conds(),
                )
                .order_by(DevTask.id)
                .limit(PENDING_DISPATCH_BATCH)
            )
        ).all()
    )
    attempted = succeeded = failed = skipped = 0
    for task_id in pending_ids:
        result = await _dispatch_dev_task(db, task_id, from_status="pending")
        if result != "skipped":
            attempted += 1
        if result == "succeeded":
            succeeded += 1
        elif result == "failed":
            failed += 1
        else:
            skipped += 1

    retry_hints = or_(*(DevTask.error.ilike(f"%{h}%") for h in _RETRYABLE_HINTS))
    non_retry_hints = or_(*(DevTask.error.ilike(f"%{h}%") for h in _SQL_NON_RETRYABLE_HINTS))
    base_cutoff = utcnow() - timedelta(minutes=FAILED_RETRY_BASE_MINUTES)
    retry_ids = list(
        (
            await db.scalars(
                select(DevTask.id)
                .join(Requirement, DevTask.requirement_id == Requirement.id)
                .where(
                    DevTask.status == "failed",
                    DevTask.retry_count < FAILED_RETRY_MAX,
                    DevTask.error.is_not(None),
                    DevTask.updated_at <= base_cutoff,
                    retry_hints,
                    ~non_retry_hints,
                    *_dispatch_guard_conds(),
                )
                .order_by(DevTask.id)
                .limit(FAILED_RETRY_BATCH)
            )
        ).all()
    )
    retried = retry_failed = retry_skipped = 0
    for task_id in retry_ids:
        task = await db.get(DevTask, task_id)
        if not task or task.status != "failed" or task.retry_count >= FAILED_RETRY_MAX:
            continue
        if not is_retryable_dev_error(task.error):
            retry_skipped += 1
            continue
        updated = task.updated_at
        if updated is not None and updated.tzinfo is None:
            updated = updated.replace(tzinfo=timezone.utc)
        interval = FAILED_RETRY_BASE_MINUTES * (2 ** (task.retry_count or 0))
        if updated is not None and utcnow() - updated < timedelta(minutes=interval):
            retry_skipped += 1
            continue
        active = await db.scalar(
            select(func.count())
            .select_from(RunnerTask)
            .where(
                RunnerTask.dev_task_id == task_id,
                RunnerTask.status.in_(("queued", "claimed", "running")),
            )
        )
        if active:
            retry_skipped += 1
            continue
        result = await _dispatch_dev_task(db, task_id, from_status="failed", inc_retry=True)
        if result == "succeeded":
            retried += 1
        elif result == "failed":
            retry_failed += 1
        else:
            retry_skipped += 1
    log.info(
        "dispatch_pending attempted=%s succeeded=%s failed=%s skipped=%s "
        "retried=%s retry_failed=%s retry_skipped=%s",
        attempted,
        succeeded,
        failed,
        skipped,
        retried,
        retry_failed,
        retry_skipped,
    )
    return {
        "attempted": attempted,
        "succeeded": succeeded,
        "failed": failed,
        "skipped": skipped,
        "retried": retried,
        "retry_failed": retry_failed,
        "retry_skipped": retry_skipped,
    }


def pending_alert_minutes() -> int:
    raw = os.environ.get("PENDING_ALERT_MINUTES", "").strip()
    try:
        value = int(raw)
    except ValueError:
        return PENDING_ALERT_MINUTES_DEFAULT
    return value if value > 0 else PENDING_ALERT_MINUTES_DEFAULT


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


async def dev_pending_timeout_alert(db: AsyncSession) -> dict:
    """开发任务 pending/queued 超过阈值仍未派发时通知认领人 + 项目负责人（24h 去重）。

    只读现有表与 notify_log（reason=task_pending_timeout 且内容含 task.code）去重，
    不发新表/新列。需求已回池或归档的任务不告警。
    """
    threshold_min = pending_alert_minutes()
    now = utcnow()
    cutoff = now - timedelta(minutes=threshold_min)
    rows = (
        await db.execute(
            select(DevTask, Requirement)
            .join(Requirement, DevTask.requirement_id == Requirement.id)
            .where(
                DevTask.status.in_(("pending", "queued")),
                DevTask.updated_at < cutoff,
                Requirement.status.notin_(("pool", "archived")),
            )
            .order_by(DevTask.id)
        )
    ).all()
    stats = {"checked": len(rows), "alerted": 0, "skipped": 0, "failed": 0}
    if not rows:
        return stats

    dedup_since = now - timedelta(hours=PENDING_ALERT_DEDUP_HOURS)
    web_base = (os.environ.get("VEGA_WEB_BASE_URL") or "").strip().rstrip("/")
    for task, req in rows:
        try:
            already = await db.scalar(
                select(NotifyLog.id)
                .where(
                    NotifyLog.reason == "task_pending_timeout",
                    NotifyLog.created_at >= dedup_since,
                    NotifyLog.content.contains(task.code),
                )
                .limit(1)
            )
            if already:
                stats["skipped"] += 1
                continue
            project = await db.get(System, task.system_id or req.system_id)
            group = await db.get(DevGroup, project.group_id) if project else None
            if not project or not group:
                stats["failed"] += 1
                log.warning("pending timeout alert skipped: project/group missing for %s", task.code)
                continue
            creator = await db.get(Person, task.creator_id) if task.creator_id else None
            claimant = await db.get(Person, req.claimant_id) if req.claimant_id else None
            owners = await project_owners(db, project.id)
            updated = _as_utc(task.updated_at or task.created_at or now)
            minutes = max(1, int((now - updated).total_seconds() // 60))
            req_path = f"/reqs/{req.id}"
            req_link = f"{web_base}{req_path}" if web_base else req_path
            lines = [
                f"⏳ 开发任务 {task.code} 已 {minutes} 分钟未派发（状态：{task.status}）",
                f"需求 {req.code}《{req.title}》 · 项目 {project.path} · {req_link}",
            ]
            if task.dispatch_error:
                lines.append(f"未派发原因：{task.dispatch_error}")
            await notify(
                db,
                group,
                "\n".join(lines),
                reason="task_pending_timeout",
                mention=merge_mentions(creator, claimant, *owners),
            )
            stats["alerted"] += 1
        except Exception:  # noqa: BLE001 单任务告警失败不影响其他任务
            stats["failed"] += 1
            log.exception("pending timeout alert failed for %s", task.code)
    log.info(
        "dev_pending_timeout_alert threshold=%sm checked=%s alerted=%s skipped=%s failed=%s",
        threshold_min,
        stats["checked"],
        stats["alerted"],
        stats["skipped"],
        stats["failed"],
    )
    return stats


async def merge_poll(db: AsyncSession) -> dict:
    """13.12 无 merge webhook → 轮询 reviewing 状态任务的 MR。"""
    from .deploy import create_virtual_deploy, handle_deploy_event

    tasks = list(
        (
            await db.scalars(
                select(DevTask)
                .where(DevTask.status.in_(["mr_created", "reviewing", "cicd"]))
                .options(selectinload(DevTask.requirement))
            )
        ).all()
    )
    merged = closed = 0
    virtual_events: list[int] = []
    for task in tasks:
        if not task.mr_iid:
            continue
        req = task.requirement
        # 活跃微调期间暂停自动收尾/升级（避免 AI 改到一半被自动合走；手动合并由下一轮微调切换分支处理）
        from .fine_tune import has_active_fine_tune

        if await has_active_fine_tune(db, req.id):
            continue
        proj = await db.get(System, task.system_id or req.system_id)
        group = await db.get(DevGroup, proj.group_id)
        gl = _gitlab(group)
        if not gl:
            continue
        async with client_ctx() as client:
            mr = await gl.mr_detail(client, proj.gitlab_project_id, task.mr_iid)
        state = mr.get("state")
        if state == "merged" and task.status != "done":
            task.status = "done"
            task.merged_at = utcnow()
            merged += 1
            event_id = await create_virtual_deploy(
                db,
                task,
                proj,
                merged_at=task.merged_at,
                merge_sha=mr.get("merge_commit_sha") or mr.get("squash_commit_sha"),
            )
            if event_id:
                virtual_events.append(event_id)
            await mark_requirement_terminal(db, req.id)
            if approved := await review_head_mismatch(
                db, proj.id, task.mr_iid, mr.get("sha")
            ):
                await notify_review_mismatch(
                    db, group, req, task, approved, mr.get("sha")
                )
            await _notify_task_final(db, group, req, task, "merged")
        elif state == "closed" and task.status != "done":
            task.status = "done"
            task.error = task.error or MR_CLOSED_MARK
            closed += 1
            await _notify_task_final(db, group, req, task, "closed")
        elif state == "opened":
            await _maybe_escalate(db, group, proj, req, task, mr)
    await db.commit()
    for event_id in virtual_events:
        try:
            await handle_deploy_event(db, event_id)
        except Exception:  # noqa: BLE001 失败留待 deploy_poll 兜底重试
            await db.rollback()
            log.exception("virtual deploy handling failed: %s", event_id)
    return {"merged": merged, "closed": closed}


async def deploy_poll(db: AsyncSession) -> dict:
    """CD 兜底：GitLab 部署记录 → deploy_event（webhook 丢事件时补录）。

    只补系统配置了 deploy_env_map 的项目；唯一键 (system, env, sha) 去重。
    另外重试 5 分钟前产生、仍未被处理的事件（上次匹配中途失败）。
    """
    from .deploy import (
        backfill_virtual_deploys,
        handle_deploy_event,
        reevaluate_pending_deployments,
    )

    systems = (await db.scalars(select(System).where(System.deploy_env_map.isnot(None)))).all()
    created = 0
    for project in systems:
        group = await db.get(DevGroup, project.group_id)
        gl = _gitlab(group)
        if not gl:
            continue
        last = await db.scalar(
            select(func.max(DeployEvent.deployed_at)).where(DeployEvent.system_id == project.id)
        )
        params = {"updated_after": last.isoformat()} if last else {}
        async with client_ctx() as client:
            try:
                rows = await gl.list_deployments(client, project.gitlab_project_id, **params)
            except httpx.HTTPError:
                log.warning("deploy_poll: list deployments failed for %s", project.path, exc_info=True)
                continue
        allowed = await deploy_allowed_refs(db, project)
        for row in rows:
            env = ((row.get("environment") or {}).get("name") or "").strip()
            sha = row.get("sha") or ""
            ref = (row.get("ref") or "").removeprefix("refs/heads/")
            if row.get("status") != "success" or not env or not sha:
                continue
            if allowed and ref not in allowed:
                continue
            exists = await db.scalar(
                select(DeployEvent.id).where(
                    DeployEvent.system_id == project.id,
                    DeployEvent.environment == env,
                    DeployEvent.sha == sha,
                )
            )
            if exists:
                continue
            raw = row.get("created_at")
            try:
                deployed_at = datetime.fromisoformat(raw.replace("Z", "+00:00")) if raw else utcnow()
            except ValueError:
                deployed_at = utcnow()
            ev = DeployEvent(
                system_id=project.id,
                gitlab_project_id=project.gitlab_project_id,
                environment=env,
                ref=ref or None,
                sha=sha,
                status="success",
                deployed_at=deployed_at,
                payload=row,
            )
            db.add(ev)
            await db.flush()
            created += 1
            await handle_deploy_event(db, ev.id)

    stale = (
        await db.scalars(
            select(DeployEvent)
            .where(
                DeployEvent.handled_at.is_(None),
                DeployEvent.deployed_at < utcnow() - timedelta(minutes=5),
            )
            .order_by(DeployEvent.id)
            .limit(20)
        )
    ).all()
    for ev in stale:
        await handle_deploy_event(db, ev.id)
    # 开关生效前已合入的历史任务：每轮补建虚拟部署（幂等）
    backfilled = await backfill_virtual_deploys(db)
    reevaluated = await reevaluate_pending_deployments(db)
    return {
        "created": created,
        "retried": len(stale),
        "reevaluated": reevaluated,
        "backfilled": backfilled["created"],
    }


# MR_CLOSED_MARK 由 terminal.py 导入（re-export 给旧调用方）


async def _notify_task_final(
    db: AsyncSession, group: DevGroup, req: Requirement, task: DevTask, kind: str
) -> None:
    """MR 到终态（合并/关闭）→ octo @plan 负责人（=任务创建人=需求认领人）。"""
    creator = await db.get(Person, task.creator_id)
    # 通知里的目标分支/负责人取任务所属仓，多仓需求下不能拿需求主仓代
    project = await db.get(System, task.system_id or req.system_id)
    owners = await project_owners(db, project.id) if project else []
    if kind == "merged":
        text = (
            f"✅ 任务 {task.code} 已合并：MR !{task.mr_iid} 已合并到 {mr_target_branch(req, project)}\n"
            f"需求 {req.code}《{req.title}》{task.mr_url or ''}\n"
            "全部任务合入并部署成功、测试完成后需求自动上线"
        )
    else:
        text = f"🚪 任务 {task.code} 结束（MR 被关闭）：!{task.mr_iid} {task.mr_url or ''}"
    await notify(
        db,
        group,
        text,
        reason="mr_merged" if kind == "merged" else "mr_closed",
        mention=merge_mentions(creator, *owners),
    )


async def _maybe_escalate(
    db: AsyncSession, group: DevGroup, project: System, req: Requirement, task: DevTask, mr: dict
) -> None:
    """MR 一直开放无人管：每 12h 升一级（1~3），每级 @审核人；第 3 级连带 @项目负责人（无则技术负责人）。

    级别单调递增、毕业即止 —— 不随 updated_at 回落重置：三级都已喊过人就不再重复打扰。"""
    updated = mr.get("updated_at")
    if not updated:
        return
    idle_h = (utcnow() - datetime.fromisoformat(updated.replace("Z", "+00:00"))).total_seconds() / 3600
    level = min(3, int(idle_h // MR_ESCALATE_HOURS))
    if level < 1 or level <= task.escalated_level:
        return
    task.escalated_level = level
    creator = await db.get(Person, task.creator_id)
    mention = [creator] if creator else []
    text = (
        f"⏰ MR 无人处理 · 等级 {level}/3：任务 {task.code} 的 MR !{task.mr_iid} "
        f"已 {int(idle_h)} 小时无动态\n需求 {req.code}《{req.title}》{task.mr_url or ''}"
    )
    if level >= 3:
        targets = await _owner_targets(db, project, group)
        if targets:
            mention += targets
            text = f"🔔 MR 无人处理已达最高级，请系统负责人介入\n{text}"
    await notify(db, group, text, reason=f"mr_escalate_l{level}", mention=mention)


def _is_notify_job(job: dict) -> bool:
    """通知脚本类 job（名字含 notify/轻推/qingtui，或 stage 就叫 Notify）。"""
    name = (job.get("name") or "").lower()
    return (
        any(w in name for w in CI_NOTIFY_NAME_WORDS)
        or (job.get("stage") or "").strip().lower() == "notify"
    )


def _job_scope(job: dict) -> str:
    return f"{job.get('name') or ''} {job.get('stage') or ''}".lower()


def _is_lint_job(job: dict) -> bool:
    """规范门禁类 job：lint / commit message / rule 检查。"""
    return any(w in _job_scope(job) for w in CI_LINT_NAME_WORDS)


def _is_build_test_job(job: dict) -> bool:
    """构建/测试/打包类 job：值得做 LLM 根因分析。"""
    return any(w in _job_scope(job) for w in CI_BUILD_TEST_NAME_WORDS)


def _ci_noise_reason(failed: list[dict], traces: dict[int, str]) -> str | None:
    """环境/流程类失败的命中原因；None = 代码类或无法判断。"""
    if not failed:
        return None
    if all(_is_notify_job(j) for j in failed):
        return "notify job"
    for job in failed:
        reason = (job.get("failure_reason") or "").strip()
        if reason in CI_ENV_FAILURE_REASONS:
            return f"failure_reason={reason}"
    for job in failed:
        trace = (traces.get(job.get("id")) or "").lower()
        for pattern in CI_NOISE_TRACE_PATTERNS:
            if pattern in trace:
                return f"trace={pattern}"
        if "build triggered successfully" in trace and (
            "build result: false" in trace or "build status unknown" in trace
        ):
            return "trace=poseidon build failed"
    return None


def _ci_failure_kind(failed: list[dict], traces: dict[int, str]) -> tuple[str, str | None]:
    """(env / lint / build-test / unknown, 命中详情)。

    全部失败 job 都是 lint 才静默：lint + 构建同时失败时，构建那半边必须告警。
    """
    if not failed:
        return "unknown", None
    noise = _ci_noise_reason(failed, traces)
    if noise:
        return "env", noise
    non_notify = [j for j in failed if not _is_notify_job(j)]
    if non_notify and all(_is_lint_job(j) for j in non_notify):
        return "lint", "lint job"
    if any(_is_build_test_job(j) for j in failed):
        return "build-test", None
    return "unknown", None


def _ci_alert_recent(project_id: int, ref: str) -> bool:
    last = _ci_alert_at.get((project_id, ref))
    return last is not None and utcnow() - last < CI_ALERT_DEDUP


async def ci_failure_analysis(db: AsyncSession, group: DevGroup, project: System, payload: dict) -> None:
    """pipeline 失败 → 拉 job 日志 → 规则预筛：环境/流程/规范门禁类静默，代码类才 LLM 分析 → @提交人。"""
    gl = _gitlab(group)
    if not gl:
        return
    user = payload.get("user") or {}
    attrs = payload.get("object_attributes") or {}
    ref = attrs.get("ref") or ""
    sha = attrs.get("sha") or ""
    by_user, by_email = await _gitlab_identity_maps(db, group)
    person = by_user.get(user.get("username")) or by_email.get(user.get("email"))

    jobs: list[dict] = []
    traces: dict[int, str] = {}
    fetched = False
    failed_bridges: list[str] = []
    try:
        async with client_ctx() as client:
            pipeline_id = attrs.get("id")
            jobs = await gl.pipeline_jobs(client, project.gitlab_project_id, pipeline_id)
            if not any(j.get("status") == "failed" for j in jobs):
                bridges = await gl.pipeline_bridges(client, project.gitlab_project_id, pipeline_id)
                failed_items = [b for b in bridges if b.get("status") == "failed"]
                failed_bridges = [b.get("name") or "?" for b in failed_items]
                seen: set[int] = set()
                for bridge in failed_items:
                    if len(seen) >= CI_BRIDGE_MAX_DOWNSTREAM:
                        break
                    ds_id = (bridge.get("downstream_pipeline") or {}).get("id")
                    if not ds_id or ds_id == pipeline_id or ds_id in seen:
                        continue
                    seen.add(ds_id)
                    jobs.extend(
                        await gl.pipeline_jobs(client, project.gitlab_project_id, ds_id)
                    )
            for job in jobs:
                if job.get("status") == "failed":
                    traces[job["id"]] = await gl.job_trace(
                        client, project.gitlab_project_id, job["id"]
                    )
        fetched = True
    except Exception:  # noqa: BLE001 拉取失败必须退回旧行为，不能因为预筛吞掉真告警
        log.warning("ci trace fetch failed", exc_info=True)

    failed = [j for j in jobs if j.get("status") == "failed"]
    if fetched and not failed:
        log.info(
            "ci bridge skipped project=%s ref=%s sha=%s bridges=[%s]",
            project.path,
            ref,
            sha[:8],
            ", ".join(failed_bridges),
        )
        return
    kind, detail = _ci_failure_kind(failed, traces) if fetched else ("unknown", None)
    job_list = ", ".join(f"{j.get('name')}({j.get('stage')})" for j in failed) or "-"
    log.info(
        "ci failure kind=%s project=%s ref=%s sha=%s jobs=[%s]",
        kind,
        project.path,
        ref,
        sha[:8],
        job_list,
    )
    if kind in ("env", "lint") and get_settings().ci_noise_silent:
        # 环境/流程/规范门禁类：不调 LLM、不发群，只留结构化日志；事件由调用方照常标记 handled
        if kind == "lint":
            log.info("ci lint skipped project=%s ref=%s sha=%s jobs=[%s]", project.path, ref, sha[:8], job_list)
        else:
            log.info(
                "ci noise skipped project=%s ref=%s sha=%s jobs=[%s] reason=%s",
                project.path,
                ref,
                sha[:8],
                job_list,
                detail,
            )
        return

    if _ci_alert_recent(project.id, ref):
        log.info("ci alert dedup project=%s ref=%s sha=%s", project.path, ref, sha[:8])
        return
    _ci_alert_at[(project.id, ref)] = utcnow()

    if kind == "env":
        # 排查模式（VEGA_CI_NOISE_SILENT=false）：发一行无 LLM 分析的提示
        await notify(
            db,
            group,
            f"⚠️ CI 失败（环境/流程类，未做 AI 分析）：{project.path} 分支 {ref} {sha[:8]}\n"
            f"命中：{detail}",
            reason="ci_failed",
        )
        return
    if kind == "lint":
        # 排查模式：规范门禁类失败也不再做 AI 分析
        await notify(
            db,
            group,
            f"⚠️ 规范门禁类失败，未做 AI 分析：{project.path} 分支 {ref} {sha[:8]}\n"
            f"命中：{detail}",
            reason="ci_failed",
        )
        return

    log_snippet = ""
    for job in failed:
        trace = traces.get(job.get("id"))
        if trace is not None:
            log_snippet += f"## job {job.get('name')} ({job.get('stage')})\n{trace[-4000:]}\n"

    analysis = ""
    if log_snippet:
        try:
            target = resolve_llm(None, group, person_first=False)
            analysis = await ask_llm(
                f"GitLab CI 失败了。项目 {project.path}，分支 {attrs.get('ref')}，"
                f"提交 {attrs.get('sha', '')[:8]}。\n失败 job 日志（截尾）：\n{log_snippet}\n"
                "请给出：1) 失败根因一句话 2) 修复建议（要点式，不超过 5 条）。",
                system="你是 CI 排障助手，回答精炼，中文。",
                target=target,
                group=group,
            )
        except LLMError as e:
            analysis = f"（LLM 分析失败：{e}）"

    text = (
        f"❌ CI 失败：{project.path} 分支 {attrs.get('ref')}\n"
        f"{attrs.get('sha', '')[:8]}（{user.get('name') or user.get('username', '')}）\n"
        f"失败 job：{job_list}\n"
        + (f"\n{analysis}" if analysis else "")
    )
    await notify(db, group, text, reason="ci_failed", mention=[person] if person else [])


async def mark_event_handled(db: AsyncSession, event: GitlabEvent) -> None:
    event.handled_at = utcnow()
    await db.commit()
