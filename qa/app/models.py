"""SQLAlchemy 模型。

两条贯穿全表的约定：

1. 枚举一律用 text + CHECK，不用 PostgreSQL 原生 enum —— 原生 enum 的 ALTER TYPE
   不能在事务里执行，以后加一个状态值会卡住迁移。
2. 执行域（runs / case_results / ai_calls）全部是 midscene 产物的投影副本，权威在
   产物文件本身，所以允许 reparse 覆盖重建。

测试域跑在 Vega 的同一个 PostgreSQL 库里：`qa_*` 表归本服务所有，`person` /
`dev_group` / `dev_system` / `requirement` 是 Vega 的表，这里只映射用到的列，
**只读不写**。不保留 aster 原有的 teams / projects / users 组织表。
"""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


def _pk() -> Mapped[uuid.UUID]:
    return mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


class Timestamped:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


def _in(column: str, *values: str) -> str:
    joined = ", ".join(f"'{v}'" for v in values)
    return f"{column} IN ({joined})"


# --------------------------------------------------------------------- Vega 只读表


class Person(Base):
    """Vega 人员。只读。"""

    __tablename__ = "person"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(64))
    username: Mapped[str | None] = mapped_column(String(64))
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    roles: Mapped[list | None] = mapped_column(JSON, default=list)
    # 测试通知 @ 人用；没有 octo 身份的人只能出现在正文里，不会被真正提醒
    octo_uid: Mapped[str | None] = mapped_column(String(64))


class DevGroup(Base):
    """Vega 研发组。只读。"""

    __tablename__ = "dev_group"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(64))
    project_id: Mapped[int | None] = mapped_column(Integer)
    # 测试执行通知发到组群；组独立 bot 优先，空 = 全局 bot
    octo_group_no: Mapped[str | None] = mapped_column(String(64))
    octo_bot_token_enc: Mapped[str | None] = mapped_column(Text)


class Project(Base):
    """Vega 项目。只读。"""

    __tablename__ = "project"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(128))


class GroupMember(Base):
    """Vega 研发组成员。只读，用于权限判断。"""

    __tablename__ = "group_member"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    group_id: Mapped[int] = mapped_column(Integer, index=True)
    person_id: Mapped[int] = mapped_column(Integer, index=True)


class System(Base):
    """Vega 系统（dev_system，一个 GitLab 仓库）。只读。"""

    __tablename__ = "dev_system"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    group_id: Mapped[int] = mapped_column(Integer, index=True)
    name: Mapped[str] = mapped_column(String(128))
    path: Mapped[str] = mapped_column(String(256))


class SystemOwner(Base):
    __tablename__ = "system_owner"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    system_id: Mapped[int] = mapped_column(Integer, index=True)
    person_id: Mapped[int] = mapped_column(Integer, index=True)


class SystemQaOwner(Base):
    """系统测试负责人（Vega 的 system_qa_owner）。只读。"""

    __tablename__ = "system_qa_owner"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    system_id: Mapped[int] = mapped_column(Integer, index=True)
    person_id: Mapped[int] = mapped_column(Integer, index=True)


class VegaAppSetting(Base):
    """Vega 的全局键值配置（app_setting），这里只用 octo 全局 bot token。只读。"""

    __tablename__ = "app_setting"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str | None] = mapped_column(Text)


class NotifyLog(Base):
    """Vega 的通知留痕（notify_log），集成中心的「通知记录」读它。只写。"""

    __tablename__ = "notify_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    group_id: Mapped[int] = mapped_column(Integer, index=True)
    project_id: Mapped[int | None] = mapped_column(Integer)
    octo_chat: Mapped[str | None] = mapped_column(String(64))
    mentioned_uids: Mapped[list] = mapped_column(JSON, default=list)
    content: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(String(64))
    ok: Mapped[bool] = mapped_column(Boolean, default=True)
    # Vega 的 notify_log.created_at 是 Python 侧默认值，库上没有 default，必须自己给
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )


class GroupTechLead(Base):
    __tablename__ = "group_tech_lead"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    group_id: Mapped[int] = mapped_column(Integer, index=True)
    person_id: Mapped[int] = mapped_column(Integer, index=True)


class Requirement(Base):
    """Vega 需求。只读；status=online 表示所有开发任务已合入。"""

    __tablename__ = "requirement"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    system_id: Mapped[int] = mapped_column(Integer, index=True)
    code: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(256))
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), index=True)
    claimant_id: Mapped[int | None] = mapped_column(Integer)
    # 需求文档定稿时把认领权交还池子，产品留痕为提出人（部署触发的测试结果要 @ 他）
    proposer_id: Mapped[int | None] = mapped_column(Integer)


# --------------------------------------------------------------------------- 系统配置


class SystemModelConfig(Timestamped, Base):
    """系统级的 midscene 模型配置，覆盖 worker 环境里的全局值。

    语义是**逐字段覆盖**：只填了模型名就用全局的 key，全部留空就等于没配。
    一行都不存在表示该系统完全走全局配置。

    关于密钥：这一版明文存库。约束是硬的：**api_key 绝不进任何 API 响应、
    绝不进日志**，对外只暴露 api_key_set 布尔值。
    """

    __tablename__ = "qa_system_model_configs"

    system_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("dev_system.id", ondelete="CASCADE"), primary_key=True
    )
    model_name: Mapped[str | None] = mapped_column(String(128))
    model_family: Mapped[str | None] = mapped_column(String(64))
    base_url: Mapped[str | None] = mapped_column(String(512))
    api_key: Mapped[str | None] = mapped_column(String(512))
    init_config_json: Mapped[str | None] = mapped_column(Text)
    # 推理模型默认会把 token 大量花在思考上，实测一次小请求能把 max_tokens 烧光并
    # 返回 content=null，midscene 直接解析不到结果。NULL = 跟随全局。
    reasoning_enabled: Mapped[bool | None] = mapped_column(Boolean)
    # 每月 token 限额（NULL = 不限）。执行器的 ai_calls + 平台侧 AI 调用都计入。
    token_quota: Mapped[int | None] = mapped_column(BigInteger)
    updated_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("person.id", ondelete="SET NULL")
    )


class SystemModelHealth(Base):
    """系统模型接通的最近一次探测结果（每系统一行，只保留最新）。"""

    __tablename__ = "qa_system_model_health"
    __table_args__ = (
        CheckConstraint(
            _in("status", "healthy", "unhealthy", "unknown"),
            name="ck_qa_system_model_health_status",
        ),
        CheckConstraint(
            _in("source", "periodic", "manual"),
            name="ck_qa_system_model_health_source",
        ),
    )

    system_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("dev_system.id", ondelete="CASCADE"), primary_key=True
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="unknown")
    model_name: Mapped[str | None] = mapped_column(String(128))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    message: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="periodic")
    checked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class ProjectEnvironment(Timestamped, Base):
    """项目的一套测试环境（一份地址 + 一组变量），项目下所有系统共用。

    任务只存环境名；执行时按系统所属项目解析成同名的项目环境。
    """

    __tablename__ = "qa_project_environments"
    __table_args__ = (
        UniqueConstraint("project_id", "name", name="uq_qa_project_environments_name"),
        UniqueConstraint("project_id", "code", name="uq_qa_project_environments_code"),
        Index("ix_qa_project_environments_project", "project_id"),
        Index(
            "uq_qa_project_environments_default",
            "project_id",
            unique=True,
            postgresql_where=text("is_default"),
        ),
    )

    id: Mapped[uuid.UUID] = _pk()
    project_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("project.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    # 稳定标识：任务按 code 绑定环境，环境改名不打断已配置的任务
    code: Mapped[str] = mapped_column(String(96), nullable=False)
    base_url: Mapped[str | None] = mapped_column(String(512))
    # 环境级出网代理：浏览器与数据源都从这里走
    proxy_url: Mapped[str | None] = mapped_column(String(512))
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("person.id", ondelete="SET NULL")
    )


class ProjectEnvironmentVariable(Timestamped, Base):
    """环境变量。密钥值在库里是 Fernet 密文，接口只回 value_set。"""

    __tablename__ = "qa_project_environment_variables"
    __table_args__ = (
        UniqueConstraint(
            "environment_id", "key", name="uq_qa_project_environment_variables_key"
        ),
        CheckConstraint(
            _in("value_mode", "fixed", "random_string", "random_number"),
            name="ck_qa_project_environment_variables_value_mode",
        ),
        # 随机值的长度只对随机模式有意义：fixed 必须为空，随机模式必须在 1..128
        CheckConstraint(
            "(value_mode = 'fixed' AND random_length IS NULL)"
            " OR (value_mode <> 'fixed' AND random_length BETWEEN 1 AND 128)",
            name="ck_qa_project_environment_variables_random_length",
        ),
        Index(
            "ix_qa_project_environment_variables_env", "environment_id"
        ),
    )

    id: Mapped[uuid.UUID] = _pk()
    environment_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("qa_project_environments.id", ondelete="CASCADE"),
        nullable=False,
    )
    key: Mapped[str] = mapped_column(String(128), nullable=False)
    value: Mapped[str | None] = mapped_column(Text)
    # fixed：值就是 value；random_*：每次执行现生成，不回显
    value_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default="fixed", server_default="fixed"
    )
    random_length: Mapped[int | None] = mapped_column(Integer)
    is_secret: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    description: Mapped[str | None] = mapped_column(String(255))


# ----------------------------------------------------------------------- 功能与用例


class Feature(Timestamped, Base):
    __tablename__ = "qa_features"
    __table_args__ = (
        # 同级唯一：顶层与子级分开用部分唯一索引，跨父级允许同名。
        # 不用 (system_id, parent_id, name) + NULLS NOT DISTINCT，避免依赖 PG 15+。
        Index(
            "uq_qa_features_root_name",
            "system_id",
            "name",
            unique=True,
            postgresql_where=text("parent_id IS NULL"),
        ),
        Index(
            "uq_qa_features_sibling_name",
            "system_id",
            "parent_id",
            "name",
            unique=True,
            postgresql_where=text("parent_id IS NOT NULL"),
        ),
        CheckConstraint(
            _in("stage", "in_iteration", "released"), name="ck_qa_features_stage"
        ),
        Index("ix_qa_features_system", "system_id"),
        Index("ix_qa_features_requirement", "requirement_id"),
        Index("ix_qa_features_parent", "parent_id"),
    )

    id: Mapped[uuid.UUID] = _pk()
    system_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("dev_system.id", ondelete="CASCADE"), nullable=False
    )
    # 自引用：None 表示顶层功能。FK 用默认 NO ACTION —— 单独删父节点会被数据库拦住，
    # 接口层先给出 409。
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("qa_features.id")
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    # 关联 Vega 需求；回归类功能不挂需求时为 NULL
    requirement_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("requirement.id", ondelete="SET NULL")
    )
    # 禅道/Jira 里的需求编号，可填多个（逗号分隔）。存原文而不是数组：
    # 用户怎么写的就怎么展示。
    requirement_ids: Mapped[str | None] = mapped_column(String(255))
    # 保留 aster 的分期字段；Vega 前端暂不暴露
    stage: Mapped[str] = mapped_column(String(16), nullable=False, default="in_iteration")
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("person.id", ondelete="SET NULL")
    )
    updated_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("person.id", ondelete="SET NULL")
    )

    cases: Mapped[list["TestCase"]] = relationship(
        back_populates="feature", cascade="all, delete-orphan"
    )
    # passive_deletes：删父功能时不要让 SQLAlchemy 把子节点的 parent_id 置 NULL；
    # 接口层会先拦截有子功能的删除，数据库 FK 是最后一道保险。
    children: Mapped[list["Feature"]] = relationship(
        back_populates="parent",
        foreign_keys=[parent_id],
        passive_deletes=True,
    )
    parent: Mapped["Feature | None"] = relationship(
        back_populates="children",
        remote_side=[id],
        foreign_keys=[parent_id],
    )


class TestCase(Timestamped, Base):
    __tablename__ = "qa_test_cases"
    __table_args__ = (
        UniqueConstraint("feature_id", "name", name="uq_qa_test_cases_feature_name"),
        CheckConstraint(
            "stage_override IS NULL OR " + _in("stage_override", "in_iteration", "released"),
            name="ck_qa_test_cases_stage_override",
        ),
        CheckConstraint(
            "priority IS NULL OR " + _in("priority", "P0", "P1", "P2", "P3"),
            name="ck_qa_test_cases_priority",
        ),
        Index("ix_qa_test_cases_feature", "feature_id"),
    )

    id: Mapped[uuid.UUID] = _pk()
    feature_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("qa_features.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    # 一个用例 = 一个 midscene YAML 文档（可含多个 cases）
    yaml_content: Mapped[str] = mapped_column(Text, nullable=False)
    # 这条用例是为哪些缺陷补的（禅道/Jira 的 bug 单号，逗号分隔可多个）
    defect_ids: Mapped[str | None] = mapped_column(String(255))
    priority: Mapped[str | None] = mapped_column(String(4))
    # NULL 表示分期跟随所属功能；有值表示单独钉选
    stage_override: Mapped[str | None] = mapped_column(String(16))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("person.id", ondelete="SET NULL")
    )
    updated_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("person.id", ondelete="SET NULL")
    )

    feature: Mapped[Feature] = relationship(back_populates="cases")

    @property
    def effective_stage(self) -> str:
        """用例的生效分期。派生而非落存，所以功能转正后不可能出现不一致。"""
        return self.stage_override or self.feature.stage

    @property
    def system_id(self) -> int | None:
        """用例本身不存系统，靠 feature 上溯。"""
        return self.feature.system_id if self.feature else None


class TestCaseVersion(Base):
    """用例的一次内容快照。创建、保存、AI 修复、回滚都会各留一版。"""

    __tablename__ = "qa_test_case_versions"
    __table_args__ = (
        UniqueConstraint("case_id", "version_no", name="uq_qa_test_case_versions_no"),
        CheckConstraint(
            _in("change_source", "create", "manual", "ai_fix", "rollback", "backfill"),
            name="ck_qa_test_case_versions_source",
        ),
        Index("ix_qa_test_case_versions_case", "case_id", "version_no"),
    )

    id: Mapped[uuid.UUID] = _pk()
    case_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("qa_test_cases.id", ondelete="CASCADE"),
        nullable=False,
    )
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    yaml_content: Mapped[str] = mapped_column(Text, nullable=False)
    priority: Mapped[str | None] = mapped_column(String(4))
    defect_ids: Mapped[str | None] = mapped_column(String(255))
    stage_override: Mapped[str | None] = mapped_column(String(16))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    change_source: Mapped[str] = mapped_column(String(16), nullable=False, default="manual")
    change_note: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("person.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


# ----------------------------------------------------------------------- 任务与回归


class TestTask(Timestamped, Base):
    __tablename__ = "qa_test_tasks"
    __table_args__ = (
        CheckConstraint(
            _in("type", "case_run", "feature_regression", "requirement_test", "adhoc"),
            name="ck_qa_test_tasks_type",
        ),
        CheckConstraint(
            _in("status", "draft", "queued", "running", "completed", "failed", "cancelled"),
            name="ck_qa_test_tasks_status",
        ),
        CheckConstraint(
            _in("case_selection_mode", "snapshot", "dynamic"),
            name="ck_qa_test_tasks_selection_mode",
        ),
        Index("ix_qa_test_tasks_system", "system_id"),
        Index("ix_qa_test_tasks_requirement", "requirement_id"),
        Index("ix_qa_test_tasks_status", "status"),
        CheckConstraint(
            "gate_min_pass_rate IS NULL OR (gate_min_pass_rate >= 0 AND gate_min_pass_rate <= 1)",
            name="ck_qa_test_tasks_gate_min_pass_rate",
        ),
        # 部署触发的幂等键：同一次部署、同一需求只建一个测试任务
        Index(
            "uq_qa_test_tasks_deploy_req",
            "deploy_event_id",
            "requirement_id",
            unique=True,
            postgresql_where=text("deploy_event_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = _pk()
    system_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("dev_system.id", ondelete="CASCADE"), nullable=False
    )
    # 需求触发时记录来源；普通功能执行/回归为 NULL
    requirement_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("requirement.id", ondelete="SET NULL")
    )
    # 部署触发时记录来源事件（vega.deploy_event.id）；人工发起为 NULL
    deploy_event_id: Mapped[int | None] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    type: Mapped[str] = mapped_column(String(24), nullable=False, default="case_run")
    description: Mapped[str | None] = mapped_column(Text)
    # draft / queued 由人工设置；running / completed / failed 由 runs 聚合派生
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    case_selection_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="snapshot")
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 环境名而不是环境 id；NULL = 使用系统的「默认」环境
    environment_name: Mapped[str | None] = mapped_column(String(64))
    # 环境稳定标识：环境改名不影响已配置的任务；NULL 视为 default
    environment_code: Mapped[str | None] = mapped_column(String(96))
    # 质量门：批次收尾时按这几个条件给结论，不满足则 gate_status=failed
    gate_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    gate_min_pass_rate: Mapped[Decimal | None] = mapped_column(Numeric(6, 4))
    gate_fail_on_p0: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("person.id", ondelete="SET NULL")
    )
    features: Mapped[list[Feature]] = relationship(secondary="qa_task_features")


class TaskFeature(Base):
    __tablename__ = "qa_task_features"

    task_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("qa_test_tasks.id", ondelete="CASCADE"),
        primary_key=True,
    )
    feature_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("qa_features.id", ondelete="CASCADE"),
        primary_key=True,
    )


class TaskCase(Base):
    """任务的用例集合 —— 权威字段，决定执行时暂存哪些 YAML。"""

    __tablename__ = "qa_task_cases"
    __table_args__ = (UniqueConstraint("task_id", "case_id", name="uq_qa_task_cases"),)

    id: Mapped[uuid.UUID] = _pk()
    task_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("qa_test_tasks.id", ondelete="CASCADE"),
        nullable=False,
    )
    case_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("qa_test_cases.id", ondelete="CASCADE"),
        nullable=False,
    )
    # 血缘：这个用例是通过哪个功能被选进来的
    source_feature_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("qa_features.id", ondelete="SET NULL")
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 流程编排合入任务时带来的节点属性（自由用例为默认值）。
    # 执行侧暂未消费这两列，先随快照存下来，避免合入后再编辑流程时丢条件。
    is_flow_node: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    condition: Mapped[dict | None] = mapped_column(JSONB)
    repeat_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )


# --------------------------------------------------------------------- 执行域（投影）


class RunBatch(Timestamped, Base):
    """一次任务执行的批次 —— 用户视角的「一次执行」。

    run 是技术粒度：一次 midscene 进程只能跑一个系统（YAML 里的 base_url 是系统级的），
    批次是这两者之间的一层。执行记录按批次展示，点进去才看到各 run，
    再往下是功能 / 用例 / midscene 报告。不存聚合指标，一律从 runs 现算。
    """

    __tablename__ = "qa_run_batches"
    __table_args__ = (
        CheckConstraint(
            _in(
                "trigger",
                "manual",
                "regression",
                "rerun",
                "requirement",
                "deployment",
                # 随 aster 迁移新增：定时计划与 CI 触发
                "schedule",
                "ci",
            ),
            name="ck_qa_run_batches_trigger",
        ),
        Index("ix_qa_run_batches_system", "system_id"),
        Index("ix_qa_run_batches_task", "task_id"),
        Index("ix_qa_run_batches_parent", "parent_batch_id"),
    )

    id: Mapped[uuid.UUID] = _pk()
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("qa_test_tasks.id", ondelete="SET NULL")
    )
    system_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("dev_system.id", ondelete="CASCADE"), nullable=False
    )
    # 任务名的快照：任务改名或删除后，历史执行记录还要能显示当时叫什么
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    trigger: Mapped[str] = mapped_column(String(16), nullable=False, default="manual")
    # 重跑失败时指向源批次
    parent_batch_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("qa_run_batches.id", ondelete="SET NULL")
    )
    # 环境名快照：环境改名/删除后历史批次仍能显示当时跑的是什么
    environment_name: Mapped[str | None] = mapped_column(String(64))
    # 冻结的执行记录不参与「每任务保留最近 N 条」的自动清理
    pinned: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # 质量门结果在批次收尾时固化一次；之后任务配置变化不影响历史结论
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("person.id", ondelete="SET NULL")
    )
    # 批次完成通知只发一次：并行槽位下，最后两个 run 可能同时看到「全部终态」。
    # 用一条带条件的 UPDATE 认领通知权，谁把 NULL 改成时间戳谁负责发。
    completed_notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 同理的「开始通知只发一次」认领列：批次第一个 run 被认领时写时间戳
    started_notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # CI 门禁结论的快照（status + 明细）；NULL = 还没算过，查询时现算
    gate_status: Mapped[str | None] = mapped_column(String(16))
    gate_detail: Mapped[dict | None] = mapped_column(JSONB)

    runs: Mapped[list["Run"]] = relationship(
        back_populates="batch", passive_deletes=True
    )


class Run(Timestamped, Base):
    __tablename__ = "qa_runs"
    __table_args__ = (
        CheckConstraint(
            _in(
                "status",
                "queued",
                "preparing",
                "running",
                "parsing",
                "succeeded",
                "failed",
                "cancelled",
                "timed_out",
                "blocked",
                "skipped",
            ),
            name="ck_qa_runs_status",
        ),
        CheckConstraint(_in("run_kind", "shard", "flow", "debug"), name="ck_qa_runs_kind"),
        Index("ix_qa_runs_system", "system_id"),
        Index("ix_qa_runs_task", "task_id"),
        Index("ix_qa_runs_batch", "batch_id"),
        Index("ix_qa_runs_status", "status"),
        Index("ix_qa_runs_started", "started_at"),
        Index("ix_qa_runs_retry_of", "retry_of_run_id"),
    )

    id: Mapped[uuid.UUID] = _pk()
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("qa_test_tasks.id", ondelete="SET NULL")
    )
    system_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("dev_system.id", ondelete="CASCADE"), nullable=False
    )
    # 用户视角的「一次执行」。跨系统的任务会拆成多个 run，它们共享同一个 batch。
    batch_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("qa_run_batches.id", ondelete="SET NULL")
    )
    # 环境快照：id 用于追溯，name/base_url 用于环境被改名/删除后仍可读
    environment_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("qa_project_environments.id", ondelete="SET NULL"),
    )
    environment_name: Mapped[str | None] = mapped_column(String(64))
    environment_base_url: Mapped[str | None] = mapped_column(String(512))

    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    # flow：一个编排节点一个 run；shard：普通分片 run；debug：调试试跑
    run_kind: Mapped[str] = mapped_column(
        String(16), nullable=False, default="shard", server_default="shard"
    )
    # 编排数据传递：前置 run 的 capture 输出合并成 inputs，本 run 的输出回写 outputs
    flow_inputs: Mapped[dict | None] = mapped_column(JSONB)
    flow_outputs: Mapped[dict | None] = mapped_column(JSONB)
    # 前置输出是否已经全部合并；有前置的编排节点在合并完成前不能被认领
    flow_inputs_ready: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    # 条件分支：{variable, op, value}；condition_passed=False 时不能认领
    condition: Mapped[dict | None] = mapped_column(JSONB)
    condition_passed: Mapped[bool | None] = mapped_column(Boolean)
    # 固定循环展开后的序号/总数（1-based）
    loop_index: Mapped[int | None] = mapped_column(Integer)
    loop_total: Mapped[int | None] = mapped_column(Integer)
    # 认领这个 run 的 worker 进程。多 worker 下用来判断「原 worker 是否还活着」，
    # 只有拥有者失联时才允许恢复逻辑把它标失败。
    owner_worker_id: Mapped[str | None] = mapped_column(String(64))
    # 调试试跑：用例内容直接挂在 run 上，不落 TestCase；统计查询一律排除
    is_debug: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    debug_yaml: Mapped[str | None] = mapped_column(Text)
    debug_step_limit: Mapped[int | None] = mapped_column(Integer)
    # 试跑是否使用 AI 缓存（跨 run 共享目录）。默认开：验证过的步骤第二次直接命中
    debug_cache: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # 执行时绑定的用例版本：{case_id: {version_id, version_no}}。
    # 执行记录查看 YAML 时按这里跳转，而不是跳到用例的最新版本。
    case_versions: Mapped[dict | None] = mapped_column(JSONB)
    # 单系统任务分片：这个 run 只跑其中一部分用例；为空表示老数据/不分片
    case_ids: Mapped[list[str] | None] = mapped_column(JSONB)
    # 会话过期自动重试：指向原始 run；非空表示这个 run 本身已经是重试，不再二次重试
    retry_of_run_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("qa_runs.id", ondelete="SET NULL")
    )
    shard_index: Mapped[int | None] = mapped_column(Integer)
    shard_count: Mapped[int | None] = mapped_column(Integer)
    midscene_run_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    midscene_status: Mapped[str | None] = mapped_column(String(32))
    # 有失败用例时 exitCode != 0，但执行是成功的 —— 所以只用它做诊断，不用它判成败
    exit_code: Mapped[int | None] = mapped_column(Integer)

    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_ms: Mapped[int | None] = mapped_column(Integer)

    total: Mapped[int | None] = mapped_column(Integer)
    passed: Mapped[int | None] = mapped_column(Integer)
    failed: Mapped[int | None] = mapped_column(Integer)
    not_run: Mapped[int | None] = mapped_column(Integer)
    passed_after_retry: Mapped[int | None] = mapped_column(Integer)
    final_pass_rate: Mapped[float | None] = mapped_column(Numeric(6, 4))
    first_pass_rate: Mapped[float | None] = mapped_column(Numeric(6, 4))
    filtered: Mapped[int | None] = mapped_column(Integer)
    collection_errors: Mapped[int | None] = mapped_column(Integer)
    project_failures: Mapped[int | None] = mapped_column(Integer)

    work_dir: Mapped[str | None] = mapped_column(Text)
    result_dir: Mapped[str | None] = mapped_column(Text)
    report_html_path: Mapped[str | None] = mapped_column(Text)
    # 记录还在、但报告文件在旧保留策略下已被单独清掉。新策略记录与产物同生共死，
    # 所以这个字段只用于历史数据对账：前端据此把「已清理」和「本来没有报告」分开。
    report_purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # 模型漂移归因：通过率跳变时用来判断是不是换了模型/配置
    model_name: Mapped[str | None] = mapped_column(String(128))
    env_hash: Mapped[str | None] = mapped_column(String(64))

    error_message: Mapped[str | None] = mapped_column(Text)
    # 非用例本身的原因导致的失败（模型额度用尽、模型服务不可达、执行器崩了）。
    # 这些必须能和「真实的测试失败」区分开 —— 否则上游 429 会让通过率崩掉。
    failure_kind: Mapped[str | None] = mapped_column(String(32))
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("person.id", ondelete="SET NULL")
    )

    cases: Mapped[list["CaseResult"]] = relationship(
        back_populates="run", cascade="all, delete-orphan"
    )
    batch: Mapped["RunBatch | None"] = relationship(back_populates="runs")


class CaseResult(Base):
    __tablename__ = "qa_case_results"
    __table_args__ = (
        # 幂等 upsert 键。caseId/documentId 是内容哈希，不能当身份，所以只做去重而非识别
        UniqueConstraint(
            "run_id", "midscene_document_id", "case_index", name="uq_qa_case_results_identity"
        ),
        Index("ix_qa_case_results_run", "run_id"),
        Index("ix_qa_case_results_case", "test_case_id"),
        Index("ix_qa_case_results_version", "test_case_version_id"),
        Index("ix_qa_case_results_status", "status"),
    )

    id: Mapped[uuid.UUID] = _pk()
    run_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("qa_runs.id", ondelete="CASCADE"), nullable=False
    )
    # 靠 source_path 的 basename（暂存文件名 = 用例 UUID）反查，解不出则为 NULL
    test_case_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("qa_test_cases.id", ondelete="SET NULL")
    )
    # 执行时绑定的版本；版本被删后 id 置空，version_no 仍保留用于显示
    test_case_version_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("qa_test_case_versions.id", ondelete="SET NULL"),
    )
    test_case_version_no: Mapped[int | None] = mapped_column(Integer)
    midscene_document_id: Mapped[str] = mapped_column(String(128), nullable=False)
    midscene_case_id: Mapped[str] = mapped_column(String(128), nullable=False)
    source_path: Mapped[str | None] = mapped_column(String(255))
    case_index: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    # 编排节点因为前置未成功而没有执行时的原因
    blocked_reason: Mapped[str | None] = mapped_column(String(255))
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    passed_after_retry: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    run: Mapped[Run] = relationship(back_populates="cases")


class AiCall(Base):
    """ai-profile-stats.log 的逐行投影。用 bigserial，这是高频追加表。"""

    __tablename__ = "qa_ai_calls"
    __table_args__ = (
        Index("ix_qa_ai_calls_run", "run_id"),
        Index("ix_qa_ai_calls_occurred", "occurred_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("qa_runs.id", ondelete="CASCADE")
    )
    occurred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    model: Mapped[str | None] = mapped_column(String(128))
    prompt_tokens: Mapped[int | None] = mapped_column(Integer)
    completion_tokens: Mapped[int | None] = mapped_column(Integer)
    total_tokens: Mapped[int | None] = mapped_column(Integer)
    cached_input: Mapped[int | None] = mapped_column(Integer)
    cost_ms: Mapped[int | None] = mapped_column(Integer)
    raw: Mapped[str | None] = mapped_column(Text)


class CaseStability(Base):
    """每次 run 进终态后增量刷新的用例稳定性汇总。

    flaky 是这套系统的核心产品指标：AI 执行器同一个用例时过时不过，需要被显式看见
    而不是被平均掉。
    """

    __tablename__ = "qa_case_stability"

    test_case_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("qa_test_cases.id", ondelete="CASCADE"),
        primary_key=True,
    )
    runs_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    passed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    flaky: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    last_status: Mapped[str | None] = mapped_column(String(32))
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


# ------------------------------------------------------------------------ AI 结论


class AiCheck(Base):
    """AI 在某个人工节点上给出的结论（评估执行结果 / 签名前预检）。

    这张表同时当**任务队列**用：worker 在批次收尾时插一条 ``pending``，
    API 进程里的轮询协程认领它、调模型、写回结论 —— 不占那个串行跑测试的 worker。
    """

    __tablename__ = "qa_ai_checks"
    __table_args__ = (
        Index("ix_qa_ai_checks_entity", "entity_type", "entity_id"),
        Index("ix_qa_ai_checks_due", "status", "created_at"),
    )

    id: Mapped[uuid.UUID] = _pk()
    # batch（执行结果评估）/ task（任务预检）
    entity_type: Mapped[str] = mapped_column(String(16), nullable=False)
    entity_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    # healthy / risky / needs_attention；纯文本结论为 None
    verdict: Mapped[str | None] = mapped_column(String(24))
    summary: Mapped[str | None] = mapped_column(Text)
    # 结构化明细：reasons / advice / markdown …
    detail: Mapped[dict | None] = mapped_column(JSONB)
    model_name: Mapped[str | None] = mapped_column(String(128))
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AiTokenUsage(Base):
    """平台侧 AI 调用的 token 流水（生成用例 / 执行评估 / 预检）。

    执行器自己的 token 在 ai_calls 里 —— 两边按系统汇总成「当月用量」，
    和系统配置里的 token_quota 比较。只记流水不记余额。
    """

    __tablename__ = "qa_ai_token_usage"
    __table_args__ = (
        Index("ix_qa_ai_token_usage_system_time", "system_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    system_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("dev_system.id", ondelete="CASCADE"), nullable=False
    )
    # case_draft / assess / precheck / model_test
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AppSetting(Base):
    """全局运行时设置（永远只有 id=1 这一行）。

    max_concurrent_runs 是**全局**并发上限：所有 worker 加起来最多同时跑这么多
    run。run_shard_size 是单系统任务的分片粒度；0 表示不分片。
    """

    __tablename__ = "qa_app_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    max_concurrent_runs: Mapped[int] = mapped_column(Integer, nullable=False, default=4)
    run_shard_size: Mapped[int] = mapped_column(Integer, nullable=False, default=4)
    # 全部通过的批次是否还要调模型评估：AI 评估每次都是一笔真实成本。
    ai_assess_failures_only: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    updated_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("person.id", ondelete="SET NULL")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class WorkerHeartbeat(Base):
    """worker 进程心跳。每个进程一行，启动注册，退出删除，运行中每 10 秒更新。

    恢复逻辑只处理「心跳过期」的 worker 名下的 run —— 否则新 worker 一启动就会
    把其他 worker 正在跑的测试全部标失败（这是多 worker 水平扩容的硬前提）。
    """

    __tablename__ = "qa_worker_heartbeats"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    hostname: Mapped[str | None] = mapped_column(String(255))
    pid: Mapped[int | None] = mapped_column(Integer)
    slots: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    heartbeat_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

# ------------------------------------------------------------------ 新增：流程编排
#
# 以下表由「同步 aster-qa 新功能」引入。作用域统一落到 Vega 的维度上：
# 流程按 system（一次 midscene 只能跑一个系统），环境/文件/数据源按 project
# （qa_project_environments 就是项目级的），人员一律 person.id。
# 流程模板（用例的有向无环图 + 条件/重复）与任务侧的边分开存：模板改版不影响
# 已排队任务的执行顺序，任务侧是合入时的快照。


class CaseFlow(Timestamped, Base):
    """用例流程模板。nodes/edges 的编辑历史在版本表里，这里只存当前版本号。"""

    __tablename__ = "qa_case_flows"
    __table_args__ = (
        UniqueConstraint("system_id", "name", name="uq_qa_case_flows_name"),
        CheckConstraint("current_version_no >= 1", name="ck_qa_case_flows_version"),
        Index("ix_qa_case_flows_system", "system_id"),
    )

    id: Mapped[uuid.UUID] = _pk()
    system_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("dev_system.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    current_version_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("person.id", ondelete="SET NULL")
    )
    updated_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("person.id", ondelete="SET NULL")
    )


class CaseFlowVersion(Base):
    """流程的一次快照。create / manual / rollback 各留一版。

    nodes/edges 存 JSONB 而不是引用节点表：回滚只要换一份 JSON，不必重建行，
    也不会和「当前图」互相踩。
    """

    __tablename__ = "qa_case_flow_versions"
    __table_args__ = (
        UniqueConstraint("flow_id", "version_no", name="uq_qa_case_flow_versions_no"),
        CheckConstraint(
            _in("change_source", "create", "manual", "rollback"),
            name="ck_qa_case_flow_versions_source",
        ),
        Index("ix_qa_case_flow_versions_flow", "flow_id", "version_no"),
    )

    id: Mapped[uuid.UUID] = _pk()
    flow_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("qa_case_flows.id", ondelete="CASCADE"),
        nullable=False,
    )
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    nodes: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    edges: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    change_source: Mapped[str] = mapped_column(
        String(16), nullable=False, default="manual"
    )
    change_note: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("person.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class CaseFlowNode(Base):
    __tablename__ = "qa_case_flow_nodes"
    __table_args__ = (
        Index("ix_qa_case_flow_nodes_case", "case_id"),
    )

    flow_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("qa_case_flows.id", ondelete="CASCADE"),
        primary_key=True,
    )
    case_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("qa_test_cases.id", ondelete="CASCADE"),
        primary_key=True,
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 画布坐标：前端拖拽后原样回存，后端不解释
    position_x: Mapped[float | None] = mapped_column(Float)
    position_y: Mapped[float | None] = mapped_column(Float)
    # {"variable": "token", "op": "eq", "value": "x"}；NULL = 无条件执行
    condition: Mapped[dict | None] = mapped_column(JSONB)
    repeat_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )


class CaseFlowEdge(Base):
    __tablename__ = "qa_case_flow_edges"
    __table_args__ = (
        CheckConstraint(
            "case_id <> depends_on_case_id", name="ck_qa_case_flow_edges_no_self"
        ),
        ForeignKeyConstraint(
            ["flow_id", "case_id"],
            ["qa_case_flow_nodes.flow_id", "qa_case_flow_nodes.case_id"],
            ondelete="CASCADE",
            name="fk_qa_case_flow_edges_node",
        ),
        ForeignKeyConstraint(
            ["flow_id", "depends_on_case_id"],
            ["qa_case_flow_nodes.flow_id", "qa_case_flow_nodes.case_id"],
            ondelete="CASCADE",
            name="fk_qa_case_flow_edges_dep",
        ),
        Index("ix_qa_case_flow_edges_dep", "depends_on_case_id"),
    )

    flow_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    case_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    depends_on_case_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True
    )


class TaskCaseDependency(Base):
    """任务用例之间的执行依赖（流程合入任务时的快照）。

    复合外键指向 qa_task_cases(task_id, case_id)：用例一旦从任务里移除，
    它的边自动消失，不会留下悬挂依赖。
    """

    __tablename__ = "qa_task_case_dependencies"
    __table_args__ = (
        CheckConstraint(
            "case_id <> depends_on_case_id",
            name="ck_qa_task_case_dependencies_no_self",
        ),
        ForeignKeyConstraint(
            ["task_id", "case_id"],
            ["qa_task_cases.task_id", "qa_task_cases.case_id"],
            ondelete="CASCADE",
            name="fk_qa_task_case_dependencies_case",
        ),
        ForeignKeyConstraint(
            ["task_id", "depends_on_case_id"],
            ["qa_task_cases.task_id", "qa_task_cases.case_id"],
            ondelete="CASCADE",
            name="fk_qa_task_case_dependencies_dep",
        ),
        Index("ix_qa_task_case_dependencies_task", "task_id"),
    )

    task_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    case_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    depends_on_case_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True
    )


# ------------------------------------------------- 新增：环境级数据源 / 会话 / 文件


class EnvironmentDataSource(Timestamped, Base):
    """环境级数据库连接（dbAssert 用）。密码在库里是 Fernet 密文，接口只回 password_set。"""

    __tablename__ = "qa_environment_data_sources"
    __table_args__ = (
        UniqueConstraint(
            "environment_id", "name", name="uq_qa_environment_data_sources_name"
        ),
        CheckConstraint(
            _in("dialect", "mysql", "oceanbase", "postgres"),
            name="ck_qa_environment_data_sources_dialect",
        ),
        Index("ix_qa_environment_data_sources_env", "environment_id"),
    )

    id: Mapped[uuid.UUID] = _pk()
    environment_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("qa_project_environments.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(32), nullable=False)
    dialect: Mapped[str] = mapped_column(String(16), nullable=False, default="mysql")
    host: Mapped[str] = mapped_column(String(255), nullable=False)
    port: Mapped[int] = mapped_column(Integer, nullable=False, default=3306)
    database: Mapped[str] = mapped_column(String(128), nullable=False)
    username: Mapped[str] = mapped_column(String(128), nullable=False)
    password: Mapped[str] = mapped_column(Text, nullable=False)
    ssl: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    charset: Mapped[str] = mapped_column(
        String(32), nullable=False, default="utf8mb4", server_default="utf8mb4"
    )
    connect_timeout_ms: Mapped[int] = mapped_column(
        Integer, nullable=False, default=5000, server_default="5000"
    )
    statement_timeout_ms: Mapped[int] = mapped_column(
        Integer, nullable=False, default=5000, server_default="5000"
    )
    max_rows: Mapped[int] = mapped_column(
        Integer, nullable=False, default=100, server_default="100"
    )


class ProjectSessionConfig(Timestamped, Base):
    """环境级登录会话保持配置：每个环境独立选择登录/检查用例。"""

    __tablename__ = "qa_project_session_configs"
    __table_args__ = (
        CheckConstraint(
            "ttl_seconds BETWEEN 60 AND 86400",
            name="ck_qa_project_session_configs_ttl",
        ),
        Index("ix_qa_project_session_configs_project", "project_id"),
    )

    environment_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("qa_project_environments.id", ondelete="CASCADE"),
        primary_key=True,
    )
    project_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("project.id", ondelete="CASCADE"), nullable=False
    )
    login_case_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("qa_test_cases.id", ondelete="SET NULL")
    )
    check_case_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("qa_test_cases.id", ondelete="SET NULL")
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    ttl_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=1800)
    retry_on_expiry: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("person.id", ondelete="SET NULL")
    )
    updated_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("person.id", ondelete="SET NULL")
    )


class ProjectSessionState(Base):
    """某个项目环境的浏览器会话缓存元数据；真正的 storageState 在共享卷。"""

    __tablename__ = "qa_project_session_states"
    __table_args__ = (
        UniqueConstraint(
            "project_id", "environment_id", name="uq_qa_project_session_states_env"
        ),
        Index("ix_qa_project_session_states_project", "project_id"),
    )

    id: Mapped[uuid.UUID] = _pk()
    project_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("project.id", ondelete="CASCADE"), nullable=False
    )
    environment_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("qa_project_environments.id", ondelete="CASCADE"),
        nullable=False,
    )
    login_case_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("qa_test_cases.id", ondelete="SET NULL")
    )
    login_case_version_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("qa_test_case_versions.id", ondelete="SET NULL"),
    )
    storage_path: Mapped[str] = mapped_column(String(512), nullable=False)
    base_url_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    refreshed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 最近一次成功跑过检查用例的时间；编排节点多时用来复用检查结果
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)


class ProjectFile(Timestamped, Base):
    """环境测试文件（YAML 里 upload 节点引用的素材）。内容在共享卷，这里只存元数据。

    文件按环境绑定：同一个 key 可以在不同环境指向不同文件，执行时按所选环境解析。
    storage_path 是相对 assets_dir 的路径，换机器/容器时不用改库。
    """

    __tablename__ = "qa_project_files"
    __table_args__ = (
        UniqueConstraint(
            "environment_id", "key", name="uq_qa_project_files_environment_key"
        ),
        Index("ix_qa_project_files_project", "project_id"),
        Index("ix_qa_project_files_environment", "environment_id"),
    )

    id: Mapped[uuid.UUID] = _pk()
    project_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("project.id", ondelete="CASCADE"), nullable=False
    )
    environment_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("qa_project_environments.id", ondelete="CASCADE"),
        nullable=False,
    )
    # YAML 里 upload 节点引用的逻辑名，例如 INVOICE_PDF
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    original_name: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str | None] = mapped_column(String(128))
    size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_path: Mapped[str] = mapped_column(String(512), nullable=False)
    description: Mapped[str | None] = mapped_column(String(255))
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("person.id", ondelete="SET NULL")
    )


# ------------------------------------------------------------- 新增：迭代 / 标签


class Iteration(Timestamped, Base):
    """迭代。Vega 没有 team 维度，迭代按 system 划分（一个系统一个迭代节奏）。"""

    __tablename__ = "qa_iterations"
    __table_args__ = (
        UniqueConstraint("system_id", "name", name="uq_qa_iterations_system_name"),
        CheckConstraint(
            _in("status", "planned", "active", "released", "archived"),
            name="ck_qa_iterations_status",
        ),
        Index("ix_qa_iterations_system", "system_id"),
    )

    id: Mapped[uuid.UUID] = _pk()
    system_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("dev_system.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="planned")
    start_date: Mapped[date | None] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)


class Tag(Timestamped, Base):
    """任务标签。按 system 划分，可选归属某个迭代。"""

    __tablename__ = "qa_tags"
    __table_args__ = (
        UniqueConstraint("system_id", "name", name="uq_qa_tags_system_name"),
        Index("ix_qa_tags_system", "system_id"),
        Index("ix_qa_tags_iteration", "iteration_id"),
    )

    id: Mapped[uuid.UUID] = _pk()
    system_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("dev_system.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    color: Mapped[str | None] = mapped_column(String(16))
    iteration_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("qa_iterations.id", ondelete="SET NULL")
    )
    description: Mapped[str | None] = mapped_column(Text)


class TaskTag(Base):
    __tablename__ = "qa_task_tags"
    __table_args__ = (UniqueConstraint("task_id", "tag_id", name="uq_qa_task_tags"),)

    id: Mapped[uuid.UUID] = _pk()
    task_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("qa_test_tasks.id", ondelete="CASCADE"),
        nullable=False,
    )
    tag_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("qa_tags.id", ondelete="CASCADE"), nullable=False
    )


# --------------------------------------------------------------- 新增：人工签章


class TaskSignoff(Base):
    """任务用例集的签章。case_hash 是签章时的内容指纹，用例一改就自动失效。"""


    __tablename__ = "qa_task_signoffs"
    __table_args__ = (Index("ix_qa_task_signoffs_task", "task_id"),)

    id: Mapped[uuid.UUID] = _pk()
    task_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("qa_test_tasks.id", ondelete="CASCADE"),
        nullable=False,
    )
    case_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    case_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    note: Mapped[str | None] = mapped_column(Text)
    signed_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("person.id", ondelete="SET NULL")
    )
    signed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # 撤回留痕：不删记录，只打时间戳
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("person.id", ondelete="SET NULL")
    )


class RunDependency(Base):
    """编排 run 之间的前置关系：depends_on_run_id 成功后才轮到 run_id。"""

    __tablename__ = "qa_run_dependencies"
    __table_args__ = (
        CheckConstraint("run_id <> depends_on_run_id", name="ck_qa_run_dependencies_no_self"),
        Index("ix_qa_run_dependencies_dep", "depends_on_run_id"),
    )

    run_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("qa_runs.id", ondelete="CASCADE"),
        primary_key=True,
    )
    depends_on_run_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("qa_runs.id", ondelete="CASCADE"),
        primary_key=True,
    )


class BatchReportSignoff(Base):
    """执行报告的电子签章：签的是某一次执行报告文件的 sha256。

    同一条任务的多次执行分别签章；报告重新生成后内容变了，指纹对不上，签章自动失效。
    """

    __tablename__ = "qa_batch_report_signoffs"
    __table_args__ = (Index("ix_qa_batch_report_signoffs_batch", "batch_id"),)

    id: Mapped[uuid.UUID] = _pk()
    batch_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("qa_run_batches.id", ondelete="CASCADE"),
        nullable=False,
    )
    report_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    case_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    passed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    note: Mapped[str | None] = mapped_column(Text)
    signed_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("person.id", ondelete="SET NULL")
    )
    signed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("person.id", ondelete="SET NULL")
    )


# --------------------------------------------------------------- 新增：定时执行


class TaskSchedule(Timestamped, Base):
    """任务的定时回归。next_run_at 先推进再触发，多副本下也不会重复跑。"""

    __tablename__ = "qa_task_schedules"
    __table_args__ = (
        UniqueConstraint("task_id", name="uq_qa_task_schedules_task"),
        CheckConstraint(
            _in("last_status", "queued", "skipped_overlap", "failed"),
            name="ck_qa_task_schedules_last_status",
        ),
        Index("ix_qa_task_schedules_due", "enabled", "next_run_at"),
    )

    id: Mapped[uuid.UUID] = _pk()
    task_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("qa_test_tasks.id", ondelete="CASCADE"),
        nullable=False,
    )
    cron: Mapped[str] = mapped_column(String(64), nullable=False)
    timezone: Mapped[str] = mapped_column(
        String(64), nullable=False, default="Asia/Shanghai"
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_batch_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("qa_run_batches.id", ondelete="SET NULL")
    )
    last_status: Mapped[str | None] = mapped_column(String(16))
    last_error: Mapped[str | None] = mapped_column(Text)
    overlap_skipped: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("person.id", ondelete="SET NULL")
    )


# ----------------------------------------------------------------- 新增：webhook


class Webhook(Timestamped, Base):
    """按 system 订阅执行事件。secret 明文存：HMAC 验签必须拿到原文。

    保护级别等同于数据库本身 —— 接口只回 secret_set，绝不回原文。
    """

    __tablename__ = "qa_webhooks"
    __table_args__ = (
        CheckConstraint(
            _in("kind", "generic", "wecom", "feishu", "dingtalk", "slack"),
            name="ck_qa_webhooks_kind",
        ),
        Index("ix_qa_webhooks_system", "system_id"),
    )

    id: Mapped[uuid.UUID] = _pk()
    system_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("dev_system.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="generic")
    url: Mapped[str] = mapped_column(String(500), nullable=False)
    secret: Mapped[str | None] = mapped_column(String(255))
    events: Mapped[str] = mapped_column(String(255), nullable=False)
    # 用例一多，YAML 正文能把 payload 顶到几百 KB，默认不发
    include_yaml: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("person.id", ondelete="SET NULL")
    )


class WebhookDelivery(Base):
    """一次投递记录。payload 入队时固化成 jsonb —— 重试要发同一份字节。"""

    __tablename__ = "qa_webhook_deliveries"
    __table_args__ = (
        Index("ix_qa_webhook_deliveries_due", "status", "next_attempt_at"),
        Index("ix_qa_webhook_deliveries_hook", "webhook_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = _pk()
    webhook_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("qa_webhooks.id", ondelete="CASCADE"),
        nullable=False,
    )
    event: Mapped[str] = mapped_column(String(40), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    response_status: Mapped[int | None] = mapped_column(Integer)
    response_snippet: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# ----------------------------------------------------------------- 新增：AI 草稿


class CaseAiDraft(Timestamped, Base):
    """AI 对话草稿：按人员 + 用例/功能保存，换浏览器或清缓存后还能看到之前的对话。"""

    __tablename__ = "qa_case_ai_drafts"
    __table_args__ = (
        # 一份草稿只能挂在一个目标上：修改用例挂 case，新建用例挂 feature
        CheckConstraint(
            "(case_id IS NOT NULL) <> (feature_id IS NOT NULL)",
            name="ck_qa_case_ai_drafts_target",
        ),
        UniqueConstraint("person_id", "case_id", name="uq_qa_case_ai_drafts_case"),
        UniqueConstraint(
            "person_id", "feature_id", name="uq_qa_case_ai_drafts_feature"
        ),
        Index("ix_qa_case_ai_drafts_person", "person_id"),
    )

    id: Mapped[uuid.UUID] = _pk()
    person_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("person.id", ondelete="CASCADE"), nullable=False
    )
    case_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("qa_test_cases.id", ondelete="CASCADE")
    )
    feature_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("qa_features.id", ondelete="CASCADE")
    )
    # {"messages": [{"role", "content"}], "yaml": str|null, "input": str}
    state: Mapped[dict] = mapped_column(JSONB, nullable=False)


class ExternalLink(Timestamped, Base):
    """外部系统对象和平台对象的稳定映射。

    Vega 适配：作用域是 vega 系统（system_id），不是 aster 的项目。
    local_id 是多态的（feature/case），所以不建外键；删除本地对象时由业务代码清理，
    外部对象改名/重复导入都靠这张表识别。
    """

    __tablename__ = "qa_external_links"
    __table_args__ = (
        UniqueConstraint(
            "system_id",
            "provider",
            "external_type",
            "external_id",
            name="uq_qa_external_links_external",
        ),
        Index("ix_qa_external_links_local", "local_type", "local_id"),
    )

    id: Mapped[uuid.UUID] = _pk()
    system_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("dev_system.id", ondelete="CASCADE"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    external_type: Mapped[str] = mapped_column(String(16), nullable=False)
    # OpenAPI 的 operation id 可能是 "METHOD 很长的路径"，64 不够
    external_id: Mapped[str] = mapped_column(String(512), nullable=False)
    local_type: Mapped[str] = mapped_column(String(16), nullable=False)
    local_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    # provider 自己的元数据，例如 OpenAPI operation 的响应 schema
    meta: Mapped[dict | None] = mapped_column(JSONB)


class EnvironmentProbe(Base):
    """环境连通性探测的一次请求/结果。

    浏览器跑在 worker 上，只有 worker 那边才知道这个环境到底通不通，
    所以探测做成队列：接口写请求，worker 认领后回填结果。
    """

    __tablename__ = "qa_environment_probes"
    __table_args__ = (
        Index("ix_qa_environment_probes_pending", "environment_id", "requested_at"),
        Index("ix_qa_environment_probes_done", "environment_id", "finished_at"),
    )

    id: Mapped[uuid.UUID] = _pk()
    environment_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("qa_project_environments.id", ondelete="CASCADE"),
        nullable=False,
    )
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    proxy_url: Mapped[str | None] = mapped_column(String(512))
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ok: Mapped[bool | None] = mapped_column(Boolean)
    http_status: Mapped[int | None] = mapped_column(Integer)
    title: Mapped[str | None] = mapped_column(String(300))
    body_len: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(String(400))
    message: Mapped[str | None] = mapped_column(String(400))
    worker_id: Mapped[str | None] = mapped_column(String(64))
