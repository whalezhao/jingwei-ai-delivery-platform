"""全部数据表。加密字段后缀 _enc 存 Fernet 密文。"""

from __future__ import annotations

import random
from datetime import date, datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# utcnow() 产出带时区的时间，PG 侧列必须是 timestamptz——asyncpg 拒绝把 aware 值写进
# timestamp without time zone（SQLite 忽略 tz，读回仍 naive，比较处已各自补时区）。
TZDateTime = DateTime(timezone=True)


class Person(Base):
    __tablename__ = "person"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(64))
    # Vega 登录名：与 GitLab 身份解耦（一个人可以有多个 GitLab 账号）
    username: Mapped[str | None] = mapped_column(String(64), unique=True)
    # 预设头像 key（web/public/avatars/aNN.svg），只允许内置头像、不上传；
    # 新用户默认随机分配一张，之后仍可清空
    avatar: Mapped[str | None] = mapped_column(String(32), default=lambda: f"a{random.randint(1, 12)}")
    gitlab_username: Mapped[str | None] = mapped_column(String(128), unique=True)
    gitlab_email: Mapped[str | None] = mapped_column(String(190))
    octo_uid: Mapped[str | None] = mapped_column(String(64), index=True)
    password_hash: Mapped[str | None] = mapped_column(String(256))  # 空 = 不能登录
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    # 研发体系角色（JSON 数组，可多选）：决定谁能认领需求——未定稿只认 product，
    # 定稿后只认 dev。空数组 = 无角色，两段都认领不了
    roles: Mapped[list | None] = mapped_column(JSON, default=list)

    # 人员级 LLM（resolve_llm 第一优先级）
    llm_base_url: Mapped[str | None] = mapped_column(String(512))
    llm_api_key_enc: Mapped[str | None] = mapped_column(Text)
    llm_model: Mapped[str | None] = mapped_column(String(128))
    llm_effort: Mapped[str | None] = mapped_column(String(16))  # 思考等级 low/medium/xhigh
    llm_auto_compact: Mapped[str | None] = mapped_column(String(16))  # 自动压缩阈值 auto / >=100000；空=继承

    # agent-memory 业务用户 user_key（sk-mem-…），未绑走平台公共 key
    am_user_key_enc: Mapped[str | None] = mapped_column(Text)

    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)


class Project(Base):
    """项目：公司级团队分割单位；下挂多个研发组，负责人由 project_leader 指定。

    项目群（octo）只放本项目各研发组的负责人，作为管理阶段的汇报场所。
    """

    __tablename__ = "project"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    code: Mapped[str | None] = mapped_column(String(16))
    octo_group_no: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)

    leaders: Mapped[list[ProjectLeader]] = relationship(back_populates="project", cascade="all,delete-orphan")


class ProjectLeader(Base):
    """项目总负责人（多个）：关注本项目各研发组负责人的汇报，也是最终升级对象。"""

    __tablename__ = "project_leader"
    __table_args__ = (UniqueConstraint("project_id", "person_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("project.id"), index=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("person.id"), index=True)
    project: Mapped[Project] = relationship(back_populates="leaders")


class PersonGitlabAccount(Base):
    """人员名下的一个 GitLab 身份（可多个）；token 加密，接口只回 has_token。

    (base_url, username) 唯一：一个 GitLab 账号只能挂在一个人名下。
    """

    __tablename__ = "person_gitlab_account"
    __table_args__ = (UniqueConstraint("base_url", "username"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("person.id"), index=True)
    base_url: Mapped[str] = mapped_column(String(256))  # 如 https://git.example.com
    # GitLab 侧 id：用户自己录入 token 时由 /user 回填；从成员名单自动建档时可能没有
    gitlab_user_id: Mapped[int | None] = mapped_column(Integer)
    username: Mapped[str] = mapped_column(String(190))
    name: Mapped[str] = mapped_column(String(190), default="")
    email: Mapped[str] = mapped_column(String(190), default="")
    # 空 = 只有身份没有 token（成员名单自动建档）；派发开发任务前本人需要补录 token
    token_enc: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)


class DevGroup(Base):
    __tablename__ = "dev_group"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    # 所属项目（迁移期可空，页面按空值提示补挂）
    project_id: Mapped[int | None] = mapped_column(ForeignKey("project.id"), index=True)
    gitlab_base_url: Mapped[str | None] = mapped_column(String(256))  # 如 https://git.example.com
    gitlab_token_enc: Mapped[str | None] = mapped_column(Text)
    # 本组专用的 GitLab 机器账号（权限隔离）；仅展示与校验，token 在 gitlab_token_enc
    gitlab_bot_username: Mapped[str | None] = mapped_column(String(190))
    llm_base_url: Mapped[str | None] = mapped_column(String(512))
    llm_api_key_enc: Mapped[str | None] = mapped_column(Text)
    llm_model: Mapped[str | None] = mapped_column(String(128))
    llm_effort: Mapped[str | None] = mapped_column(String(16))  # 思考等级 low/medium/xhigh
    llm_auto_compact: Mapped[str | None] = mapped_column(String(16))  # 自动压缩阈值 auto / >=100000；空=继承
    octo_group_no: Mapped[str | None] = mapped_column(String(64))
    octo_bot_token_enc: Mapped[str | None] = mapped_column(Text)  # 组独立 bot token，空=用全局
    am_team_id: Mapped[str | None] = mapped_column(String(64))
    webhook_secret: Mapped[str | None] = mapped_column(String(128), index=True)  # 单址 webhook 靠它识别组
    scan_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    auto_webhook: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)

    members: Mapped[list[GroupMember]] = relationship(back_populates="group", cascade="all,delete-orphan")


class GroupMember(Base):
    """组内人员的 octo 侧身份 + 三段式对配状态。"""

    __tablename__ = "group_member"
    __table_args__ = (UniqueConstraint("group_id", "person_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("dev_group.id"), index=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("person.id"), index=True)
    person: Mapped[Person] = relationship()
    group: Mapped[DevGroup] = relationship(back_populates="members")

    octo_uid: Mapped[str | None] = mapped_column(String(64))
    octo_nickname: Mapped[str | None] = mapped_column(String(128))
    # 本人在本研发组使用的 GitLab 身份；唯一约束 = 一个账号只能绑一条组员记录（一组一账号）
    gitlab_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("person_gitlab_account.id"), unique=True
    )
    # agent-memory 的 agent id（agent 挂在 team 下，所以存组-人对上；默认取 gitlab_username）
    am_agent_id: Mapped[str | None] = mapped_column(String(64))
    # auto_exact / auto_ai / pending / manual / unmatched
    match_status: Mapped[str] = mapped_column(String(16), default="unmatched")
    match_confidence: Mapped[float | None] = mapped_column(Float)
    match_reason: Mapped[str | None] = mapped_column(String(512))
    manual_lock: Mapped[bool] = mapped_column(Boolean, default=False)


class System(Base):
    __tablename__ = "dev_system"
    __table_args__ = (UniqueConstraint("group_id", "gitlab_project_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("dev_group.id"), index=True)
    gitlab_project_id: Mapped[int] = mapped_column(Integer)
    path: Mapped[str] = mapped_column(String(256))  # group/repo
    name: Mapped[str] = mapped_column(String(128))
    code_prefix: Mapped[str] = mapped_column(String(12))  # 需求编号前缀，如 PMS
    default_branch: Mapped[str] = mapped_column(String(64), default="master")
    # AI 开发任务创建分支的基准分支；空 = 回退 default_branch
    dev_base_branch: Mapped[str | None] = mapped_column(String(64))
    # MR 落在系统上：feature 分支合到哪个分支由系统自己定（原研发组配置，组级无意义）
    mr_target_branch: Mapped[str] = mapped_column(String(64), default="nightly")
    # 路径前缀（JSON 数组，None=未配置）：命中 audit_prefixes 的 MR 触发 CRG 审计；
    # auto_approve_prefixes 全命中才允许自动放行（fail-closed）
    audit_prefixes: Mapped[list | None] = mapped_column(JSON)
    auto_approve_prefixes: Mapped[list | None] = mapped_column(JSON)
    # 部署触发测试：GitLab 环境名 → QA 项目环境名，如 [{"gitlab":"test","qa":"测试环境"}]；空 = 关闭
    deploy_env_map: Mapped[list | None] = mapped_column(JSON)
    # 允许触发测试的部署分支；空 = 回退 mr_target_branch
    deploy_refs: Mapped[list | None] = mapped_column(JSON)
    # 是否支持自动部署：false = MR 合并后自动生成虚拟部署事件（无需 GitLab 部署）
    auto_deploy: Mapped[bool] = mapped_column(Boolean, default=True)
    # agent-memory 绑定（系统级优先，组 am_team_id 兜底）：随 claude 调用以 x-team-id /
    # x-agent-id 头下发，proxy 据此直选注入团队资产，跳过会话初始化提问
    am_team_id: Mapped[str | None] = mapped_column(String(64))
    am_agent_id: Mapped[str | None] = mapped_column(String(64))
    # 微调预览配置（JSON）：{frontend:{cwd,cmd,port,health_path,env}, backend:{...}, test_cmd}
    # 空 = 由 runner 读取仓库 .vega/preview.json 或自动识别
    preview_config: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)

    pms: Mapped[list[SystemPM]] = relationship(back_populates="system", cascade="all,delete-orphan")
    owners: Mapped[list[SystemOwner]] = relationship(back_populates="system", cascade="all,delete-orphan")
    qa_owners: Mapped[list[SystemQaOwner]] = relationship(
        back_populates="system", cascade="all,delete-orphan"
    )


class SystemPM(Base):
    """系统技术负责人：MR 卡住升级的备份收件人（系统没配则落到组负责人）；不收日报。"""

    __tablename__ = "system_pm"
    __table_args__ = (UniqueConstraint("system_id", "person_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    system_id: Mapped[int] = mapped_column(ForeignKey("dev_system.id"), index=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("person.id"), index=True)
    system: Mapped[System] = relationship(back_populates="pms")


class SystemOwner(Base):
    """系统负责人：MR 卡住时的一级升级对象；无响应再升到组负责人。"""

    __tablename__ = "system_owner"
    __table_args__ = (UniqueConstraint("system_id", "person_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    system_id: Mapped[int] = mapped_column(ForeignKey("dev_system.id"), index=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("person.id"), index=True)
    system: Mapped[System] = relationship(back_populates="owners")


class SystemQaOwner(Base):
    """系统测试负责人：测试执行开始/结果在研发组 octo 群 @ 的人。"""

    __tablename__ = "system_qa_owner"
    __table_args__ = (UniqueConstraint("system_id", "person_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    system_id: Mapped[int] = mapped_column(ForeignKey("dev_system.id", ondelete="CASCADE"), index=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("person.id", ondelete="CASCADE"), index=True)
    system: Mapped[System] = relationship(back_populates="qa_owners")


class GroupTechLead(Base):
    """研发组负责人：代码日报/周报/月报的 @ 对象，也是系统没配技术负责人时的兜底。"""

    __tablename__ = "group_tech_lead"
    __table_args__ = (UniqueConstraint("group_id", "person_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("dev_group.id"), index=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("person.id"), index=True)


class Requirement(Base):
    __tablename__ = "requirement"

    id: Mapped[int] = mapped_column(primary_key=True)
    system_id: Mapped[int] = mapped_column(ForeignKey("dev_system.id"), index=True)
    code: Mapped[str] = mapped_column(String(64), unique=True)  # REQ-PMS-2610-007
    title: Mapped[str] = mapped_column(String(256))
    description: Mapped[str | None] = mapped_column(Text)
    # requirement / bug：Bug 没有需求文档，认领后直接进入方案讨论
    req_type: Mapped[str] = mapped_column(String(16), default="requirement")
    # pool / claimed / planned / confirmed / archived / online（已上线）
    status: Mapped[str] = mapped_column(String(16), default="pool", index=True)
    # 迭代版本标签，逗号分隔（如 V2.3,V2.4）；迭代状态不落库，由 status==online 推导成「正式」
    tags: Mapped[str | None] = mapped_column(String(256))
    claimant_id: Mapped[int | None] = mapped_column(ForeignKey("person.id"))
    # 需求提出人：产品认领并定稿文档后，认领权移交开发，产品留在这里供展示
    proposer_id: Mapped[int | None] = mapped_column(ForeignKey("person.id"))
    # 需求讨论与方案讨论各用一条 session（agent / 资产注入不同，不能串）
    req_session_id: Mapped[str | None] = mapped_column(String(64))
    plan_session_id: Mapped[str | None] = mapped_column(String(64))
    plan_runner_id: Mapped[int | None] = mapped_column(ForeignKey("runner_node.id"))
    plan_md: Mapped[str | None] = mapped_column(Text)
    # 方案返工回路：CRG 初审不可通过时，由方案阶段的 AM 专家出修订稿 → EGM 复审 → 重新派发
    rework_round: Mapped[int] = mapped_column(Integer, default=0)
    # planning（等修订稿）/ reviewing（等 Goldfish 复审）；NULL = 正常流程
    rework_state: Mapped[str | None] = mapped_column(String(16))
    rework_team_id: Mapped[str | None] = mapped_column(String(64))
    rework_agent_id: Mapped[str | None] = mapped_column(String(64))
    # Bug 反馈链：父需求（上一轮）与轮次（0=非反馈单，1..N=Bug 反馈第 N 轮）
    parent_requirement_id: Mapped[int | None] = mapped_column(
        ForeignKey("requirement.id"), index=True
    )
    bug_round: Mapped[int] = mapped_column(Integer, default=0)
    # 创建反馈时按系统快照的迭代分支 {"<system_id>": "branch"}，后续轮次继承
    iteration_branches: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, onupdate=utcnow)

    docs: Mapped[list[RequirementDoc]] = relationship(back_populates="requirement", cascade="all,delete-orphan")
    tasks: Mapped[list[DevTask]] = relationship(back_populates="requirement")


class RequirementSystem(Base):
    """需求关联的仓库：主仓固定对应 requirement.system_id，其余是同一需求要一起改的仓。

    requirement.system_id 保留为唯一主仓（编号前缀、认领权限、旧接口都取它），
    这张表只补「还涉及哪些仓」；一个需求的多仓必须在同一研发组（共用 GitLab token）。
    """

    __tablename__ = "requirement_system"
    __table_args__ = (UniqueConstraint("requirement_id", "system_id", name="uq_requirement_system"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    requirement_id: Mapped[int] = mapped_column(ForeignKey("requirement.id"), index=True)
    system_id: Mapped[int] = mapped_column(ForeignKey("dev_system.id"), index=True)
    # primary / related：主仓行与需求同时创建，定稿按每个仓各建一个开发任务
    role: Mapped[str] = mapped_column(String(16), default="related")


class RequirementDoc(Base):
    """需求文档（多版本，其一为定稿版本）。"""

    __tablename__ = "requirement_doc"

    id: Mapped[int] = mapped_column(primary_key=True)
    requirement_id: Mapped[int] = mapped_column(ForeignKey("requirement.id"), index=True)
    filename: Mapped[str] = mapped_column(String(256))
    version: Mapped[int] = mapped_column(Integer, default=1)  # 同需求内自增
    is_final: Mapped[bool] = mapped_column(Boolean, default=False)  # 定稿版本（同需求唯一）
    # 原始文件字节：平台只做传递；runner 下载到节点后由模型用 document skills 解析
    content: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)

    requirement: Mapped[Requirement] = relationship(back_populates="docs")


class PlanVersion(Base):
    """plan 模式方案版本：每次 AI 修改出一份 md 快照，confirm 时标记定稿。"""

    __tablename__ = "plan_version"

    id: Mapped[int] = mapped_column(primary_key=True)
    requirement_id: Mapped[int] = mapped_column(ForeignKey("requirement.id"), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    content: Mapped[str] = mapped_column(Text)
    is_final: Mapped[bool] = mapped_column(Boolean, default=False)  # 定稿方案（同需求唯一）
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)


class PlanReview(Base):
    """EGM Goldfish 方案评审：一轮评审一行，报告留库供前端抽屉回看。

    status=incomplete 是 EGM 的「评委读不到 persona/标准，自报未完成」——
    必须与 done 分开记，否则会把一次没跑成的评审当成「通过」。
    """

    __tablename__ = "plan_review"

    id: Mapped[int] = mapped_column(primary_key=True)
    requirement_id: Mapped[int] = mapped_column(ForeignKey("requirement.id"), index=True)
    plan_version_id: Mapped[int | None] = mapped_column(ForeignKey("plan_version.id"))
    runner_task_id: Mapped[int | None] = mapped_column(ForeignKey("runner_task.id"), index=True)
    status: Mapped[str] = mapped_column(String(16), default="running")  # running/done/incomplete/failed/cancelled
    report_md: Mapped[str | None] = mapped_column(Text)
    findings: Mapped[list | None] = mapped_column(JSON)  # 报告里能解析出 JSON 条目时填，否则空
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, onupdate=utcnow)

    @property
    def blocker_count(self) -> int:
        return sum(
            1
            for f in (self.findings or [])
            if str((f or {}).get("severity") or "").lower() == "blocker"
        )


class DevTask(Base):
    __tablename__ = "dev_task"

    id: Mapped[int] = mapped_column(primary_key=True)
    requirement_id: Mapped[int] = mapped_column(ForeignKey("requirement.id"), index=True)
    # 任务所属仓库：多仓需求每仓一个任务；NULL = 加列前的旧任务，回落到需求的 system_id
    system_id: Mapped[int | None] = mapped_column(ForeignKey("dev_system.id"), index=True)
    code: Mapped[str] = mapped_column(String(80), unique=True)  # TASK-REQ-PMS-2610-007-2
    # pending / queued / running / pushed / mr_created / reviewing / cicd / done / failed
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    creator_id: Mapped[int] = mapped_column(ForeignKey("person.id"))  # 下发人（=认领人）
    am_agent_id: Mapped[str | None] = mapped_column(String(64))  # agent-memory agent
    # 定稿拆解出的任务切面：标题 + 只属于自己的实现范围（多任务并行、互不越界）
    title: Mapped[str | None] = mapped_column(String(256))
    scope: Mapped[str | None] = mapped_column(Text)
    branch: Mapped[str | None] = mapped_column(String(256))
    mr_iid: Mapped[int | None] = mapped_column(Integer)
    mr_url: Mapped[str | None] = mapped_column(String(512))
    error: Mapped[str | None] = mapped_column(Text)
    # MR 无人处理升级等级（每 12h 一级、3 级封顶；单调递增，毕业即止）
    escalated_level: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, onupdate=utcnow)
    # MR 合入时间：部署触发测试按「合入时间 vs 部署时间」判断待测；旧数据为空回退 updated_at
    merged_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    # 本次执行用的模型/prompt/参数快照：换模型或改 prompt 后，历史结果仍可解释
    snapshot: Mapped[dict | None] = mapped_column(JSON)
    # 0 = 首轮；>0 = 第几次返工派发的任务（工作台据此分两段画执行顺序）
    rework_round: Mapped[int] = mapped_column(Integer, default=0)
    # 为什么没派发出去（例如认领人没绑定本组的 GitLab 账号）；派发成功时清空
    dispatch_error: Mapped[str | None] = mapped_column(Text)
    # 自动重试次数（仅可恢复失败）；耗尽后保持 failed，原因见 error
    retry_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    requirement: Mapped[Requirement] = relationship(back_populates="tasks")


class DeployEvent(Base):
    """GitLab 部署事件：CD 完成信号的落点，按 (系统, 环境, 提交) 去重。"""

    __tablename__ = "deploy_event"
    __table_args__ = (
        UniqueConstraint("system_id", "environment", "sha", name="uq_deploy_event_env_sha"),
        Index("ix_deploy_event_system_time", "system_id", "deployed_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    system_id: Mapped[int] = mapped_column(
        ForeignKey("dev_system.id", ondelete="CASCADE"), index=True
    )
    gitlab_project_id: Mapped[int] = mapped_column(Integer)
    environment: Mapped[str] = mapped_column(String(64))
    ref: Mapped[str | None] = mapped_column(String(256))
    sha: Mapped[str] = mapped_column(String(64))
    # success / failed / canceled / running —— 只有 success 会触发测试
    status: Mapped[str] = mapped_column(String(16))
    deployed_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    payload: Mapped[dict | None] = mapped_column(JSON)
    # 匹配处理完成时间；为空表示还没处理（webhook 后台任务失败会留待重试）
    handled_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    result: Mapped[dict | None] = mapped_column(JSON)
    # 系统不支持自动部署时，MR 合入后自动生成的虚拟部署事件
    is_virtual: Mapped[bool] = mapped_column(Boolean, default=False)


class PlanMessage(Base):
    __tablename__ = "plan_message"

    id: Mapped[int] = mapped_column(primary_key=True)
    requirement_id: Mapped[int] = mapped_column(ForeignKey("requirement.id"), index=True)
    role: Mapped[str] = mapped_column(String(16))  # user / assistant
    content: Mapped[str] = mapped_column(Text)
    # 两种讨论各一条会话历史：requirement / plan。历史行默认 plan（双模式上线前只有方案讨论）
    mode: Mapped[str] = mapped_column(String(16), default="plan")
    # 本轮由 EGM 设计技能接管（brainstorm/draft/resolve）；工作台方案卡片据此标 EGM 参与
    egm: Mapped[bool] = mapped_column(Boolean, default=False)
    # 该轮用户在输入框选的团队/专家（空 = 项目/研发组默认）；每轮随请求头生效
    team_id: Mapped[str | None] = mapped_column(String(64))
    agent_id: Mapped[str | None] = mapped_column(String(64))
    # 用户消息的发言者 person.id（前端按作者渲染头像/名字）；历史行没有作者，界面显示「未记录」。
    # 刻意不用 ForeignKey：线上列由 deploy/migrations 添加且无约束，这里保持一致避免新库结构漂移
    author_id: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)


class PlanAttachment(Base):
    """需求对话的附件：上传后暂挂，随消息发出时绑定 message_id。

    平台只存原始字节并转给 runner；附件目录会加入模型可读范围，图片可直接 Read。
    """

    __tablename__ = "plan_attachment"

    id: Mapped[int] = mapped_column(primary_key=True)
    requirement_id: Mapped[int] = mapped_column(ForeignKey("requirement.id"), index=True)
    message_id: Mapped[int | None] = mapped_column(ForeignKey("plan_message.id"), index=True)
    uploaded_by: Mapped[int] = mapped_column(ForeignKey("person.id"))
    filename: Mapped[str] = mapped_column(String(256))
    mime: Mapped[str] = mapped_column(String(128), default="application/octet-stream")
    # 列表/回放只取元数据，不把图片字节一起读进内存
    size: Mapped[int] = mapped_column(Integer, default=0)
    content: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)


class PlanEvent(Base):
    """plan 会话过程留痕（思考/工具链/子代理进度）：SSE 只广播，刷新后要能回放思考链。

    message_id 在回合结束时回填到该轮 assistant 消息上，前端按消息重放过程。
    """

    __tablename__ = "plan_event"

    id: Mapped[int] = mapped_column(primary_key=True)
    requirement_id: Mapped[int] = mapped_column(ForeignKey("requirement.id"), index=True)
    runner_task_id: Mapped[int] = mapped_column(ForeignKey("runner_task.id"), index=True)
    message_id: Mapped[int | None] = mapped_column(ForeignKey("plan_message.id"), index=True)
    seq: Mapped[int] = mapped_column(Integer)  # 同任务内序号，跨批次续增
    kind: Mapped[str] = mapped_column(String(16))  # thinking/tool_use/tool_result/raw
    payload: Mapped[dict] = mapped_column(JSON)  # 前端 plan_raw 同款形状
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)


class RunnerNode(Base):
    __tablename__ = "runner_node"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    token_hash: Mapped[str] = mapped_column(String(64))  # sha256hex
    # 遗留列：旧库 NOT NULL 无默认值，删掉映射会令旧库插入失败；已不参与任何逻辑
    slots: Mapped[int] = mapped_column(Integer, default=2)
    status: Mapped[str] = mapped_column(String(16), default="offline")  # online/offline
    last_heartbeat: Mapped[datetime | None] = mapped_column(TZDateTime)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)


class RunnerTask(Base):
    """任务队列。plan_turn 粘性：payload.plan_runner_id 决定只能被哪个 runner 领。"""

    __tablename__ = "runner_task"

    id: Mapped[int] = mapped_column(primary_key=True)
    type: Mapped[str] = mapped_column(String(16), index=True)  # plan_turn / dev_task
    payload: Mapped[dict] = mapped_column(JSON)
    # git_token / claude_env 等秘密：加密落库，认领时解密并入返回的 payload（内存态）
    secrets: Mapped[str | None] = mapped_column(Text)
    # queued / claimed / running / done / failed / cancelled
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    runner_id: Mapped[int | None] = mapped_column(ForeignKey("runner_node.id"))
    # 认领它的 runner 进程标识：同名 runner 重启会复用同一 node 行，靠它区分重启前后的任务
    runner_boot_id: Mapped[str | None] = mapped_column(String(64))
    requirement_id: Mapped[int | None] = mapped_column(ForeignKey("requirement.id"), index=True)
    dev_task_id: Mapped[int | None] = mapped_column(ForeignKey("dev_task.id"), index=True)
    error: Mapped[str | None] = mapped_column(Text)
    enqueued_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    claimed_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(TZDateTime)


class DevTaskEvent(Base):
    """开发任务过程留痕：runner 回传的 claude 事件（思考/文本/工具调用/结果），前端回放用。

    SSE 只广播不落库，不看直播就丢了 —— 这里把 dev_task 的全过程存下来。
    """

    __tablename__ = "dev_task_event"

    id: Mapped[int] = mapped_column(primary_key=True)
    dev_task_id: Mapped[int] = mapped_column(ForeignKey("dev_task.id"), index=True)
    seq: Mapped[int] = mapped_column(Integer)  # 同任务内序号，跨批次续增
    kind: Mapped[str] = mapped_column(String(16))  # text/thinking/tool_use/tool_result/result/raw
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)


class MrReview(Base):
    """MR 初审结论 + 自动放行状态机。一行 = 一个 (project, iid, sha) 的完整生命周期。

    verdict/gate 是初审侧（gate 非空表示初审时 CI 未绿，放行前须复查转绿）；
    flow_state 是放行侧（空=待处理，hold_not_mergeable 非终态下轮重试）。
    """

    __tablename__ = "mr_review"
    __table_args__ = (UniqueConstraint("system_id", "mr_iid", "head_sha"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    system_id: Mapped[int] = mapped_column(ForeignKey("dev_system.id"), index=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("dev_group.id"), index=True)
    mr_iid: Mapped[int] = mapped_column(Integer)
    head_sha: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(256), default="")
    source_branch: Mapped[str | None] = mapped_column(String(256))
    target_branch: Mapped[str | None] = mapped_column(String(256))
    changed_files: Mapped[list] = mapped_column(JSON, default=list)  # 命中 audit_prefixes 的文件
    verdict: Mapped[str] = mapped_column(String(16))  # approve / modify / failed
    summary: Mapped[str | None] = mapped_column(Text)
    issues: Mapped[list] = mapped_column(JSON, default=list)
    gate: Mapped[str] = mapped_column(String(32), default="")  # "" 或 ci:<status>
    pipeline_url: Mapped[str | None] = mapped_column(String(512))  # gate 对应 pipeline 页面地址（CI 失败跳转）
    commented: Mapped[bool] = mapped_column(Boolean, default=False)
    flow_state: Mapped[str] = mapped_column(String(24), default="")  # "" / merged / conflict_notified / hold_not_mergeable
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, onupdate=utcnow)


class EgmReport(Base):
    """项目级 EGM 产物：bootstrap（README 树）与 drift（设计-代码漂移）。

    bootstrap 会写大量文件，只落在独立 worktree 并推 branch 开 MR，branch 记在这里
    让人知道去哪看；drift 只读，branch 为空。
    """

    __tablename__ = "egm_report"

    id: Mapped[int] = mapped_column(primary_key=True)
    system_id: Mapped[int] = mapped_column(ForeignKey("dev_system.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # bootstrap / drift
    runner_task_id: Mapped[int | None] = mapped_column(ForeignKey("runner_task.id"), index=True)
    status: Mapped[str] = mapped_column(String(16), default="running")  # running/done/failed
    report_md: Mapped[str | None] = mapped_column(Text)
    branch: Mapped[str | None] = mapped_column(String(256))
    mr_url: Mapped[str | None] = mapped_column(String(512))
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, onupdate=utcnow)


class GitlabEvent(Base):
    __tablename__ = "gitlab_event"

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("dev_group.id"), index=True)
    event_type: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSON)
    handled_at: Mapped[datetime | None] = mapped_column(TZDateTime)


class NotifyLog(Base):
    __tablename__ = "notify_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("dev_group.id"), index=True)
    # 项目级通知（进项目 octo 群）时记录来源项目；组级通知为空
    project_id: Mapped[int | None] = mapped_column(ForeignKey("project.id"), index=True)
    octo_chat: Mapped[str | None] = mapped_column(String(64))
    mentioned_uids: Mapped[list] = mapped_column(JSON, default=list)
    content: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(String(64))
    ok: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)


class DailyStat(Base):
    __tablename__ = "daily_stat"
    __table_args__ = (UniqueConstraint("group_id", "stat_date", "system_id", "gitlab_author"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("dev_group.id"), index=True)
    stat_date: Mapped[date] = mapped_column(Date)
    system_id: Mapped[int] = mapped_column(ForeignKey("dev_system.id"))
    person_id: Mapped[int | None] = mapped_column(ForeignKey("person.id"))  # 匹配不到人为空
    gitlab_author: Mapped[str] = mapped_column(String(190))  # email 或 username
    commits: Mapped[int] = mapped_column(Integer, default=0)
    additions: Mapped[int] = mapped_column(Integer, default=0)
    deletions: Mapped[int] = mapped_column(Integer, default=0)


class FileStat(Base):
    """每日热点文件：同一提交按文件路径计一次，供日报热点榜与代码统计页用。"""

    __tablename__ = "file_stat"
    __table_args__ = (UniqueConstraint("group_id", "stat_date", "system_id", "path"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("dev_group.id"), index=True)
    stat_date: Mapped[date] = mapped_column(Date)
    system_id: Mapped[int] = mapped_column(ForeignKey("dev_system.id"))
    path: Mapped[str] = mapped_column(String(512))
    commits: Mapped[int] = mapped_column(Integer, default=0)
    additions: Mapped[int] = mapped_column(Integer, default=0)
    deletions: Mapped[int] = mapped_column(Integer, default=0)


class CommitFile(Base):
    """提交×文件：留下提交信息与作者，风险里用来回答「这个文件反复改，是在改什么」。"""

    __tablename__ = "commit_file"
    __table_args__ = (
        UniqueConstraint("system_id", "sha", "path"),
        Index("ix_commit_file_path", "system_id", "path", "stat_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("dev_group.id"), index=True)
    stat_date: Mapped[date] = mapped_column(Date)
    system_id: Mapped[int] = mapped_column(ForeignKey("dev_system.id"))
    path: Mapped[str] = mapped_column(String(512))
    sha: Mapped[str] = mapped_column(String(64))
    author: Mapped[str] = mapped_column(String(190), default="")
    message: Mapped[str] = mapped_column(String(500), default="")  # 只存首行
    additions: Mapped[int] = mapped_column(Integer, default=0)
    deletions: Mapped[int] = mapped_column(Integer, default=0)


class AppSetting(Base):
    """全局键值配置。目前只有 octo 全局 bot token（集成中心录入，值加密）。"""

    __tablename__ = "app_setting"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str | None] = mapped_column(Text)


class GitlabMember(Base):
    """本组 GitLab 项目成员快照：每次拉取整组覆盖，成员抽屉直接读它，不再实时逐项目拉。"""

    __tablename__ = "gitlab_member"
    __table_args__ = (UniqueConstraint("group_id", "username"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("dev_group.id"), index=True)
    username: Mapped[str] = mapped_column(String(190))
    name: Mapped[str] = mapped_column(String(190), default="")
    email: Mapped[str] = mapped_column(String(190), default="")
    synced_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)


class FineTuneThread(Base):
    """需求级微调会话：一个需求可有多个线程（历史保留），同一时刻只应有一个活跃线程。"""

    __tablename__ = "fine_tune_thread"

    id: Mapped[int] = mapped_column(primary_key=True)
    requirement_id: Mapped[int] = mapped_column(ForeignKey("requirement.id"), index=True)
    title: Mapped[str] = mapped_column(String(256), default="")
    # active / finished / archived
    status: Mapped[str] = mapped_column(String(16), default="active", index=True)
    created_by: Mapped[int] = mapped_column(ForeignKey("person.id"))
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, onupdate=utcnow)


class FineTuneTurn(Base):
    """微调对话的一轮消息：user 消息与回合收尾的 assistant 摘要各占一行。"""

    __tablename__ = "fine_tune_turn"
    __table_args__ = (Index("ix_fine_tune_turn_thread_seq", "thread_id", "seq"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    thread_id: Mapped[int] = mapped_column(ForeignKey("fine_tune_thread.id"), index=True)
    seq: Mapped[int] = mapped_column(Integer, default=1)
    role: Mapped[str] = mapped_column(String(16))  # user / assistant
    content: Mapped[str] = mapped_column(Text, default="")
    annotations: Mapped[list | None] = mapped_column(JSON)
    target_systems: Mapped[list | None] = mapped_column(JSON)  # system_id 列表
    # user: running/done/failed；assistant 固定 done
    status: Mapped[str] = mapped_column(String(16), default="done")
    error: Mapped[str | None] = mapped_column(Text)
    author_id: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)


class FineTuneJob(Base):
    """回合 × 系统执行：每仓一个 runner 任务，记录分支/提交/MR/测试摘要。"""

    __tablename__ = "fine_tune_job"

    id: Mapped[int] = mapped_column(primary_key=True)
    turn_id: Mapped[int] = mapped_column(ForeignKey("fine_tune_turn.id"), index=True)
    thread_id: Mapped[int] = mapped_column(ForeignKey("fine_tune_thread.id"), index=True)
    system_id: Mapped[int] = mapped_column(ForeignKey("dev_system.id"), index=True)
    runner_task_id: Mapped[int | None] = mapped_column(ForeignKey("runner_task.id"), index=True)
    branch: Mapped[str | None] = mapped_column(String(256))
    base_sha: Mapped[str | None] = mapped_column(String(64))
    # queued / running / done / failed / cancelled
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    commit_sha: Mapped[str | None] = mapped_column(String(64))
    mr_iid: Mapped[int | None] = mapped_column(Integer)
    mr_url: Mapped[str | None] = mapped_column(String(512))
    changed_files: Mapped[list | None] = mapped_column(JSON)
    test_summary: Mapped[dict | None] = mapped_column(JSON)
    result_text: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, onupdate=utcnow)


class FineTuneBranch(Base):
    """线程 × 系统当前分支/MR 状态（唯一），跨轮保留 worktree 与 Claude session。"""

    __tablename__ = "fine_tune_branch"
    __table_args__ = (
        UniqueConstraint("thread_id", "system_id", name="uq_fine_tune_branch_thread_system"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    thread_id: Mapped[int] = mapped_column(ForeignKey("fine_tune_thread.id"), index=True)
    system_id: Mapped[int] = mapped_column(ForeignKey("dev_system.id"), index=True)
    branch: Mapped[str] = mapped_column(String(256))
    base_branch: Mapped[str] = mapped_column(String(256))  # 目标分支快照
    base_sha: Mapped[str | None] = mapped_column(String(64))  # 新分支的起点 commit
    mr_iid: Mapped[int | None] = mapped_column(Integer)
    mr_url: Mapped[str | None] = mapped_column(String(512))
    # open / merged / closed / new（尚未建 MR）
    mr_state: Mapped[str] = mapped_column(String(16), default="new")
    last_sha: Mapped[str | None] = mapped_column(String(64))
    # reuse_open = 直接复用原开发分支/MR（原 MR 仍打开）；new_branch = 新建 fine-tune/{code}/f{n}
    strategy: Mapped[str] = mapped_column(String(16), default="new_branch")
    claude_session_id: Mapped[str | None] = mapped_column(String(64))
    # 微调 worktree / 预览所在 runner（粘性路由；多 runner 隧道 P2）
    runner_id: Mapped[int | None] = mapped_column(ForeignKey("runner_node.id"))
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, onupdate=utcnow)


class FineTuneAttachment(Base):
    """微调会话附件/标注截图：先上传拿 id，随消息绑定 turn_id。"""

    __tablename__ = "fine_tune_attachment"

    id: Mapped[int] = mapped_column(primary_key=True)
    requirement_id: Mapped[int] = mapped_column(ForeignKey("requirement.id"), index=True)
    thread_id: Mapped[int] = mapped_column(ForeignKey("fine_tune_thread.id"), index=True)
    turn_id: Mapped[int | None] = mapped_column(ForeignKey("fine_tune_turn.id"), index=True)
    uploaded_by: Mapped[int] = mapped_column(ForeignKey("person.id"))
    filename: Mapped[str] = mapped_column(String(256))
    mime: Mapped[str] = mapped_column(String(128), default="application/octet-stream")
    size: Mapped[int] = mapped_column(Integer, default=0)
    content: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)


class FineTunePreview(Base):
    """预览记录：每线程每系统最多 1 个前端 + 1 个后端；一行一个预览端口。"""

    __tablename__ = "fine_tune_preview"

    id: Mapped[int] = mapped_column(primary_key=True)
    thread_id: Mapped[int] = mapped_column(ForeignKey("fine_tune_thread.id"), index=True)
    system_id: Mapped[int] = mapped_column(ForeignKey("dev_system.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # frontend / backend
    public_port: Mapped[int] = mapped_column(Integer, index=True)  # Gateway 对外端口 18200-18299（默认，可用 VEGA_PREVIEW_PORT_START/END 调整）
    internal_port: Mapped[int | None] = mapped_column(Integer)  # runner 容器内端口
    token_hash: Mapped[str | None] = mapped_column(String(64))
    # 签名 token 的 Fernet 密文（API 发 api-call 时复用；停止时清空即可失效）
    token_enc: Mapped[str | None] = mapped_column(Text)
    # stopped / starting / running / failed
    status: Mapped[str] = mapped_column(String(16), default="stopped", index=True)
    command: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    log_tail: Mapped[str | None] = mapped_column(Text)
    runner_id: Mapped[int | None] = mapped_column(ForeignKey("runner_node.id"))
    runner_task_id: Mapped[int | None] = mapped_column(ForeignKey("runner_task.id"))
    last_active_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, onupdate=utcnow)


class FineTuneEvent(Base):
    """微调思考链/工具调用留痕（同 PlanEvent 形状），刷新后按轮回放。"""

    __tablename__ = "fine_tune_event"

    id: Mapped[int] = mapped_column(primary_key=True)
    requirement_id: Mapped[int] = mapped_column(ForeignKey("requirement.id"), index=True)
    thread_id: Mapped[int] = mapped_column(ForeignKey("fine_tune_thread.id"), index=True)
    turn_id: Mapped[int | None] = mapped_column(ForeignKey("fine_tune_turn.id"), index=True)
    runner_task_id: Mapped[int | None] = mapped_column(ForeignKey("runner_task.id"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16))
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
