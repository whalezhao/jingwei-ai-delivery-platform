"""接口的输入/输出形状。

系统、人员、需求都是 Vega 的表：这里只出现它们的整数 id，不复制人员资料。
"""

import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

ORM = ConfigDict(from_attributes=True)


class In(BaseModel):
    """所有写入模型的基类：拒绝未声明的字段，避免前端塞进意外字段。"""

    model_config = ConfigDict(extra="forbid")


# ------------------------------------------------------------------------- 系统配置


class SystemHealthOut(BaseModel):
    model_config = ORM
    status: str
    message: str | None = None
    model_name: str | None = None
    latency_ms: int | None = None
    checked_at: datetime | None = None
    source: str | None = None


class SystemOut(BaseModel):
    model_config = ORM
    id: int
    group_id: int
    name: str
    path: str
    # 系统是否已配置自己的大模型。没配就不允许执行该系统的用例。
    has_model_config: bool = False
    model_health: SystemHealthOut | None = None


class ModelConfigOut(BaseModel):
    """系统级模型配置。

    **绝不包含 api_key 本身**，只给 api_key_set 表示是否已配。
    """

    configured: bool = False
    # 还缺哪些必填项的中文名，用于界面直接说清楚「差什么」
    missing: list[str] = []
    model_name: str | None = None
    model_family: str | None = None
    base_url: str | None = None
    init_config_json: str | None = None
    api_key_set: bool = False
    # None = 跟随全局
    reasoning_enabled: bool | None = None
    # 每月 token 限额；None/0 = 不限
    token_quota: int | None = None
    # 本自然月已用（执行器 + 平台侧）
    month_tokens_used: int = 0
    model_health: SystemHealthOut | None = None


class ModelConfigIn(In):
    """逐字段覆盖：留空的字段继续用全局配置。

    api_key 用 clear_api_key 显式清除；reasoning_enabled 三态：不传=不改，
    clear_reasoning=恢复跟随全局，true/false=显式设置。
    """

    model_name: str | None = None
    model_family: str | None = None
    base_url: str | None = None
    init_config_json: str | None = None
    api_key: str | None = None
    clear_api_key: bool = False
    reasoning_enabled: bool | None = None
    clear_reasoning: bool = False
    token_quota: int | None = Field(default=None, ge=0)
    clear_token_quota: bool = False


class ModelConfigTestIn(In):
    """测试连接：留空的字段用已保存的配置，方便保存前先试。"""

    model_name: str | None = None
    base_url: str | None = None
    api_key: str | None = None


class ModelConfigTestOut(BaseModel):
    ok: bool
    message: str
    latency_ms: int = 0


# --------------------------------------------------------------------- 功能 / 用例


class FeatureOut(BaseModel):
    model_config = ORM
    id: uuid.UUID
    system_id: int
    name: str
    description: str | None
    requirement_id: int | None
    # 特性树：parent_id 为空即根节点；requirement_ids 是逗号分隔的多个需求
    parent_id: uuid.UUID | None = None
    requirement_ids: str | None = None
    stage: str
    released_at: datetime | None


class FeatureCreate(In):
    name: str = Field(min_length=1, max_length=128)
    description: str | None = None
    requirement_id: int | None = None
    parent_id: uuid.UUID | None = None
    requirement_ids: str | None = Field(default=None, max_length=255)


class FeatureUpdate(In):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = None
    requirement_id: int | None = None
    parent_id: uuid.UUID | None = None
    requirement_ids: str | None = Field(default=None, max_length=255)


class TestCaseOut(BaseModel):
    model_config = ORM
    id: uuid.UUID
    feature_id: uuid.UUID
    name: str
    description: str | None
    yaml_content: str
    priority: str | None
    defect_ids: str | None
    stage_override: str | None
    is_active: bool
    effective_stage: str
    # 用例本身只知道 feature，带上 system_id 省一次来回
    system_id: int | None = None
    # 最新版本号；前端版本历史入口用
    version_no: int | None = None
    # 步骤清单（按 case 分组用），AI 修改弹窗一开封就能试跑
    steps: list[dict] = []


class TestCaseCreate(In):
    name: str = Field(min_length=1, max_length=128)
    yaml_content: str = Field(min_length=1)
    description: str | None = None
    priority: str | None = None
    defect_ids: str | None = Field(default=None, max_length=255)
    stage_override: str | None = None
    is_active: bool = True
    change_source: str | None = None
    change_note: str | None = None


class TestCaseUpdate(In):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    yaml_content: str | None = Field(default=None, min_length=1)
    description: str | None = None
    priority: str | None = None
    defect_ids: str | None = Field(default=None, max_length=255)
    stage_override: str | None = None
    is_active: bool | None = None
    change_source: str | None = None
    change_note: str | None = None


class YamlValidateIn(In):
    yaml_content: str


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class CaseDraftIn(In):
    """对话历史由前端保存并整段回传，后端不存会话状态。"""

    messages: list[ChatMessage] = Field(min_length=1)
    current_yaml: str | None = None
    # append：只允许在已验证的步骤后追加；平台会校验前缀，被改写就丢弃这次结果
    mode: Literal["rewrite", "append"] = "rewrite"
    # 调试试跑的 run id，作为续写依据（失败步骤 + 截图）
    run_id: uuid.UUID | None = None


class CaseDraftOut(BaseModel):
    reply: str
    yaml: str | None = None
    yaml_ok: bool = False
    yaml_errors: list[str] = []
    usage: dict = {}
    diff: str | None = None
    lock_violated: bool = False
    steps: list[dict] = []


class TrialStepOption(In):
    case_index: int = Field(ge=0)
    step: int = Field(ge=0)
    # 只对 aiAct 生效
    cache: bool | None = None
    deep_locate: bool | None = None
    # 只对 aiWaitFor 生效：None = 不动，null 由模型 dump 后仍是 None
    timeout_ms: int | None = Field(default=None, ge=0, le=600_000)
    # 只对 aiAct 生效：balance 等于不写这个键
    effort: str | None = Field(default=None, pattern="^(fast|balance|deepThink)$")
    # 单步上下文（aiAct / aiAssert / aiWaitFor）：空串 = 删掉
    context: str | None = None
    # 只对 aiAssert 生效：失败文案，写在步骤级而不是 options 里
    message: str | None = None


class TrialRunIn(In):
    yaml_content: str
    # 目标 case 在文档里的位置 + 只跑到它的第 N 步；case 按顺序执行，
    # 前面的整条跑完，后面的不跑
    step_limit: int = Field(ge=1, le=60)
    case_index: int | None = Field(default=None, ge=0)
    environment_name: str | None = None
    # 跨 run 的 AI 缓存默认开；单步可在 step_options 里覆盖
    cache: bool = True
    # 单步选项：cache=False 不走缓存，deep_locate=True 开深度定位
    step_options: list[TrialStepOption] = []


class TrialRunOut(BaseModel):
    run_id: uuid.UUID
    steps: int
    case_count: int


class YamlValidateOut(BaseModel):
    ok: bool
    errors: list[str] = []
    case_count: int = 0


class CaseVersionOut(BaseModel):
    model_config = ORM
    id: uuid.UUID
    case_id: uuid.UUID
    version_no: int
    name: str
    description: str | None = None
    yaml_content: str
    priority: str | None = None
    defect_ids: str | None = None
    stage_override: str | None = None
    is_active: bool
    change_source: str
    change_note: str | None = None
    created_by: int | None = None
    created_at: datetime


class CaseDiffOut(BaseModel):
    from_version: int
    to_version: int
    diff: str


class AiFixIn(In):
    run_id: uuid.UUID | None = None


class AiFixOut(BaseModel):
    run_id: uuid.UUID
    proposed_yaml: str
    explanation: str
    diff: str
    yaml_ok: bool
    yaml_errors: list[str] = []
    model_name: str | None = None


# --------------------------------------------------------------------- 任务 / 执行


class TaskOut(BaseModel):
    model_config = ORM
    id: uuid.UUID
    system_id: int
    requirement_id: int | None
    name: str
    type: str
    description: str | None
    status: str
    retry_count: int
    environment_name: str | None = None
    # 环境 code 是环境名之外的稳定标识（名字可改，code 不改）
    environment_code: str | None = None
    # CI 质量门：批次跑完后判定是否放行
    gate_enabled: bool = False
    gate_min_pass_rate: float | None = None
    gate_fail_on_p0: bool = False
    case_selection_mode: str
    created_by: int | None = None
    created_at: datetime | None = None
    # 由列表接口聚合填充
    feature_count: int = 0
    case_count: int = 0
    last_batch_id: uuid.UUID | None = None
    last_batch_status: str | None = None
    last_run_at: datetime | None = None
    # 跨系统列表（GET /api/tasks）批量填充；系统内列表不填
    system_name: str | None = None
    group_id: int | None = None
    requirement_code: str | None = None
    requirement_title: str | None = None
    created_by_name: str | None = None


class TaskListOut(BaseModel):
    items: list[TaskOut]
    total: int


class TaskCreate(In):
    """一个任务就是一堆功能的组合；feature_ids 连同其下启用中的用例一起快照。"""

    name: str = Field(min_length=1, max_length=128)
    type: str = "case_run"
    description: str | None = None
    requirement_id: int | None = None
    retry_count: int = Field(default=0, ge=0, le=5)
    environment_name: str | None = Field(default=None, max_length=64)
    gate_enabled: bool = False
    gate_min_pass_rate: float | None = Field(default=None, ge=0, le=1)
    gate_fail_on_p0: bool = False
    feature_ids: list[uuid.UUID] = []
    run_now: bool = False


class TaskUpdate(In):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = None
    retry_count: int | None = Field(default=None, ge=0, le=5)
    environment_name: str | None = Field(default=None, max_length=64)
    gate_enabled: bool | None = None
    gate_min_pass_rate: float | None = Field(default=None, ge=0, le=1)
    gate_fail_on_p0: bool | None = None


class TaskRunIn(In):
    """勾选多个环境时，每个环境各建一条执行记录。"""

    environment_names: list[str] = []


class TaskPreflightIn(In):
    environment_name: str | None = Field(default=None, max_length=64)


class BatchPinIn(In):
    pinned: bool


class CaseIdList(In):
    case_ids: list[uuid.UUID] = []


class TaskIdList(In):
    task_ids: list[uuid.UUID] = []


class FeatureIdList(In):
    feature_ids: list[uuid.UUID] = []


class CaseResultOut(BaseModel):
    model_config = ORM
    id: uuid.UUID
    test_case_id: uuid.UUID | None
    source_path: str | None
    name: str | None
    case_index: int
    status: str
    attempt_count: int
    passed_after_retry: bool


class RunOut(BaseModel):
    model_config = ORM
    id: uuid.UUID
    task_id: uuid.UUID | None
    batch_id: uuid.UUID | None = None
    system_id: int
    status: str
    midscene_status: str | None
    exit_code: int | None
    started_at: datetime | None
    ended_at: datetime | None
    duration_ms: int | None
    total: int | None
    passed: int | None
    failed: int | None
    not_run: int | None
    passed_after_retry: int | None
    final_pass_rate: float | None
    first_pass_rate: float | None
    model_name: str | None
    error_message: str | None
    failure_kind: str | None = None
    environment_id: uuid.UUID | None = None
    environment_name: str | None = None
    environment_base_url: str | None = None


class RunProgressOut(BaseModel):
    done: int = 0
    total: int = 0
    percent: int = 0


class RunDetailOut(RunOut):
    work_dir: str | None = None
    report_available: bool = False
    # 调试试跑收尾后带上失败步骤（哪一步、为什么），用于调试面板归因
    failure_steps: list[dict] = []
    # 试跑的逐步结果（含通过）：[{case_index, step, status, reason?}]
    step_results: list[dict] = []
    ai_calls: int = 0
    ai_total_tokens: int = 0
    ai_cost_ms: int = 0
    progress: RunProgressOut = Field(default_factory=RunProgressOut)


class RunListOut(BaseModel):
    items: list[RunOut]
    total: int


class BatchFeatureOut(BaseModel):
    feature_id: str
    name: str
    stage: str
    total: int
    passed: int
    failed: int


class BatchOut(BaseModel):
    id: uuid.UUID
    task_id: uuid.UUID | None = None
    task_name: str | None = None
    task_type: str | None = None
    task_status: str | None = None
    task_feature_count: int = 0
    task_case_count: int = 0
    ai_status: str | None = None
    ai_verdict: str | None = None
    system_id: int
    name: str
    trigger: str
    environment_name: str | None = None
    pinned: bool = False
    parent_batch_id: uuid.UUID | None = None
    created_at: datetime
    created_by_name: str | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    duration_ms: int = 0
    runs: int = 0
    total: int = 0
    passed: int = 0
    failed: int = 0
    excluded_runs: int = 0
    status: str
    # 质量门最近一次落库的结论（未评估过为 None）
    gate_status: str | None = None
    features: list[BatchFeatureOut] = []


class BatchRunOut(BaseModel):
    id: uuid.UUID
    system_id: int | None = None
    system_name: str | None = None
    status: str
    total: int | None = None
    passed: int | None = None
    failed: int | None = None
    duration_ms: int | None = None
    model_name: str | None = None
    failure_kind: str | None = None
    environment_name: str | None = None
    report_available: bool = False
    started_at: datetime | None = None
    shard_index: int | None = None
    shard_count: int | None = None


class BatchDetailOut(BatchOut):
    run_items: list[BatchRunOut] = []
    # CI 质量门判定（未开启质量门时 status=disabled）
    gate: dict | None = None


class SignoffIn(In):
    note: str | None = Field(default=None, max_length=500)


class SignoffInfo(BaseModel):
    id: uuid.UUID
    case_hash: str
    case_count: int = 0
    note: str | None = None
    signed_at: datetime
    signed_by_name: str | None = None


class TaskSignoffOut(BaseModel):
    signed: bool
    # 用例按引用存、内容不冻结：签完之后有人改用例，指纹就对不上
    stale: bool = False
    current_case_count: int = 0
    signoff: SignoffInfo | None = None


class BatchSignoffInfo(BaseModel):
    id: uuid.UUID
    report_hash: str
    case_count: int | None = None
    passed: int | None = None
    failed: int | None = None
    note: str | None = None
    signed_at: datetime
    signed_by_name: str | None = None


class BatchSignoffOut(BaseModel):
    signed: bool
    # 报告重新生成或文件被清理后，旧签章不能再当有效凭证
    stale: bool = False
    report_available: bool = False
    report_hash: str | None = None
    can_sign: bool = False
    signoff: BatchSignoffInfo | None = None


class BatchListOut(BaseModel):
    items: list[BatchOut]
    total: int


# --------------------------------------------------------------------- 需求测试


class RequirementRunIn(In):
    environment_name: str | None = Field(default=None, max_length=64)


class InternalRequirementRunIn(In):
    """Vega 部署触发的内部发起请求；deploy_event_id 用于幂等。"""

    environment_name: str | None = Field(default=None, max_length=64)
    deploy_event_id: int


class RequirementTestSummaryOut(BaseModel):
    requirement_id: int
    # none / queued / running / completed / completed_with_failures / failed / cancelled
    status: str = "none"
    task_id: uuid.UUID | None = None
    batch_id: uuid.UUID | None = None
    total: int = 0
    passed: int = 0
    failed: int = 0
    not_run: int = 0
    running: int = 0
    pass_rate: float | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    updated_at: datetime | None = None


# --------------------------------------------------------------------- 环境 / 设置


class EnvironmentVariableOut(BaseModel):
    id: uuid.UUID
    key: str
    value: str | None = None
    value_mode: str = "fixed"
    random_length: int | None = None
    is_secret: bool
    value_set: bool
    description: str | None = None


class EnvironmentOut(BaseModel):
    model_config = ORM
    id: uuid.UUID
    project_id: int
    name: str
    code: str
    base_url: str | None
    proxy_url: str | None = None
    is_default: bool
    variables: list[EnvironmentVariableOut] = []


class EnvironmentIn(In):
    name: str = Field(min_length=1, max_length=64)
    base_url: str | None = Field(default=None, max_length=512)


class EnvironmentUpdate(In):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    base_url: str | None = Field(default=None, max_length=512)


class EnvironmentVariableIn(In):
    key: str = Field(min_length=1, max_length=64)
    value: str | None = None
    value_mode: str = Field(default="fixed", pattern="^(fixed|random_string|random_number)$")
    random_length: int | None = Field(default=None, ge=1, le=128)
    is_secret: bool = False
    description: str | None = Field(default=None, max_length=255)
    clear: bool = False


class EnvironmentVariablesIn(In):
    variables: list[EnvironmentVariableIn] = []


class SettingsOut(BaseModel):
    max_concurrent_runs: int
    run_shard_size: int
    ai_assess_failures_only: bool = False
    updated_at: datetime | None = None


class SettingsIn(In):
    """并发是全局上限；分片大小 0 表示一个系统一个 run，不分片。"""

    max_concurrent_runs: int | None = Field(default=None, ge=1, le=32)
    run_shard_size: int | None = Field(default=None, ge=0, le=50)
    ai_assess_failures_only: bool | None = None


class AiCheckOut(BaseModel):
    """AI 结论的统一形状：执行评估 / 任务预检。"""

    status: str
    verdict: str | None = None
    summary: str | None = None
    reasons: list[str] = []
    advice: list[str] = []
    diagnoses: list[dict] = []
    model_name: str | None = None
    error: str | None = None
    created_at: datetime | None = None


class PreflightCheckOut(BaseModel):
    key: str
    ok: bool
    severity: str
    message: str
    overridable: bool = False
    system_id: int | None = None
    system_name: str | None = None


class PreflightOut(BaseModel):
    checks: list[PreflightCheckOut]
    can_run: bool
    environment_name: str


class WorkerOut(BaseModel):
    id: str
    hostname: str | None = None
    pid: int | None = None
    slots: int
    started_at: datetime | None = None
    heartbeat_at: datetime | None = None
    age_seconds: int = 0
    active_runs: int = 0


class WorkerStatusOut(BaseModel):
    workers: list[WorkerOut]
    stale_workers: int = 0
    queued_runs: int = 0
    active_runs: int = 0
    max_concurrent_runs: int = 4
    worker_stale_seconds: int = 90
    avg_duration_ms: int | None = None
    oldest_queue_seconds: int | None = None


RunDetailOut.model_rebuild()

# --------------------------------------------------------------------- 流程编排


class CaseFlowEdgeIn(In):
    case_id: uuid.UUID
    depends_on_case_id: uuid.UUID


class FlowConditionIn(In):
    variable: str = Field(min_length=1, max_length=64)
    op: Literal["eq", "ne", "contains", "gt", "lt"] = "eq"
    value: str | int | float | bool


class CaseFlowNodeIn(In):
    case_id: uuid.UUID
    x: float | None = None
    y: float | None = None
    condition: FlowConditionIn | None = None
    repeat_count: int = Field(default=1, ge=1, le=20)


class CaseFlowIn(In):
    name: str = Field(min_length=1, max_length=128)
    description: str | None = None
    nodes: list[CaseFlowNodeIn] = []
    edges: list[CaseFlowEdgeIn] = []


class CaseFlowSummaryOut(BaseModel):
    model_config = ORM
    id: uuid.UUID
    system_id: int
    name: str
    description: str | None
    node_count: int = 0
    edge_count: int = 0
    current_version_no: int = 1
    updated_at: datetime


class CaseFlowNodeOut(BaseModel):
    case_id: uuid.UUID
    name: str
    feature_id: uuid.UUID
    feature_name: str
    priority: str | None
    position: int
    x: float | None = None
    y: float | None = None
    condition: FlowConditionIn | None = None
    repeat_count: int = 1
    depends_on: list[uuid.UUID] = []


class CaseFlowDetailOut(BaseModel):
    id: uuid.UUID
    system_id: int
    name: str
    description: str | None
    current_version_no: int = 1
    nodes: list[CaseFlowNodeOut]
    edges: list[CaseFlowEdgeIn]
    layers: list[list[uuid.UUID]] = []


class CaseFlowVersionOut(BaseModel):
    model_config = ORM
    version_no: int
    name: str
    change_source: str
    change_note: str | None = None
    created_at: datetime
    node_count: int = 0
    edge_count: int = 0


class CaseFlowVersionDetailOut(BaseModel):
    version_no: int
    name: str
    description: str | None
    nodes: list[CaseFlowNodeIn]
    edges: list[CaseFlowEdgeIn]
    change_source: str
    change_note: str | None = None
    created_at: datetime


class CaseFlowRunIn(In):
    environment_names: list[str] = []


class TaskFlowApplyIn(In):
    flow_id: uuid.UUID
    replace_dependencies: bool = False


class TaskDependencyIn(In):
    case_id: uuid.UUID
    depends_on_case_id: uuid.UUID


class TaskDependenciesIn(In):
    dependencies: list[TaskDependencyIn] = []


class TaskDependenciesOut(BaseModel):
    dependencies: list[TaskDependencyIn] = []


# ---- 数据源（环境数据库探活） ----

DataSourceDialect = Literal["mysql", "oceanbase", "postgres"]


class EnvironmentDataSourceIn(In):
    name: str = Field(
        min_length=1,
        max_length=32,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,31}$",
    )
    dialect: DataSourceDialect = "mysql"
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(default=3306, ge=1, le=65535)
    database: str = Field(min_length=1, max_length=128)
    username: str = Field(min_length=1, max_length=128)
    password: str | None = Field(default=None, max_length=512)
    ssl: bool = False
    charset: str = Field(default="utf8mb4", min_length=1, max_length=32)
    connect_timeout_ms: int = Field(default=5000, ge=500, le=60_000)
    statement_timeout_ms: int = Field(default=5000, ge=500, le=600_000)
    max_rows: int = Field(default=100, ge=1, le=10_000)

    @model_validator(mode="after")
    def _trim_text(self) -> "EnvironmentDataSourceIn":
        self.name = self.name.strip()
        self.host = self.host.strip()
        self.database = self.database.strip()
        self.username = self.username.strip()
        self.charset = self.charset.strip()
        for label, value in (
            ("名称", self.name),
            ("主机", self.host),
            ("数据库", self.database),
            ("用户名", self.username),
            ("字符集", self.charset),
        ):
            if not value:
                raise ValueError(f"{label}不能为空")
        return self


class EnvironmentDataSourceOut(BaseModel):
    model_config = ORM
    id: uuid.UUID
    environment_id: uuid.UUID
    name: str
    dialect: DataSourceDialect
    host: str
    port: int
    database: str
    username: str
    ssl: bool
    charset: str
    connect_timeout_ms: int
    statement_timeout_ms: int
    max_rows: int
    password_set: bool


class ProjectDataSourceOut(EnvironmentDataSourceOut):
    environment_name: str


class DataSourceTestIn(EnvironmentDataSourceIn):
    # 编辑未保存的表单可以直接复用已存密码
    id: uuid.UUID | None = None


class DataSourceTestOut(BaseModel):
    ok: bool
    latency_ms: int | None = None
    server_version: str | None = None
    message: str | None = None


# ---- 测试文件库 ----

class ProjectFileOut(BaseModel):
    model_config = ORM
    id: uuid.UUID
    project_id: int
    environment_id: uuid.UUID
    key: str
    original_name: str
    content_type: str | None = None
    size: int
    sha256: str
    description: str | None = None
    created_by: int | None = None
    created_by_name: str | None = None
    created_at: datetime
    updated_at: datetime
    # 当前用户能否删除（上传人 / 平台管理员）
    can_delete: bool = False


class ProjectFilePageOut(BaseModel):
    items: list[ProjectFileOut]
    total: int


# ---- 登录会话保持 ----

class SessionStateOut(BaseModel):
    environment_id: uuid.UUID
    environment_name: str
    refreshed_at: datetime | None = None
    last_used_at: datetime | None = None
    last_error: str | None = None


class SessionConfigIn(In):
    enabled: bool = False
    login_case_id: uuid.UUID | None = None
    check_case_id: uuid.UUID | None = None
    ttl_seconds: int = Field(default=1800, ge=60, le=86_400)
    retry_on_expiry: bool = True


class SessionConfigOut(BaseModel):
    project_id: int
    environment_id: uuid.UUID
    enabled: bool = False
    login_case_id: uuid.UUID | None = None
    check_case_id: uuid.UUID | None = None
    login_case_name: str | None = None
    check_case_name: str | None = None
    ttl_seconds: int = 1800
    retry_on_expiry: bool = True
    states: list[SessionStateOut] = []


# ---- 迭代 / 标签（Vega：按系统归属） ----

class IterationOut(BaseModel):
    model_config = ORM
    id: uuid.UUID
    system_id: int
    name: str
    version: str | None = None
    status: str
    start_date: date | None = None
    end_date: date | None = None


class IterationCreate(In):
    name: str = Field(min_length=1, max_length=64)
    version: str | None = None
    status: str = "planned"
    start_date: date | None = None
    end_date: date | None = None


class IterationUpdate(In):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    version: str | None = None
    status: str | None = None
    start_date: date | None = None
    end_date: date | None = None


class TagOut(BaseModel):
    model_config = ORM
    id: uuid.UUID
    system_id: int
    name: str
    color: str | None = None
    iteration_id: uuid.UUID | None = None
    description: str | None = None


class TagCreate(In):
    name: str = Field(min_length=1, max_length=64)
    color: str | None = None
    iteration_id: uuid.UUID | None = None
    description: str | None = None


class TagUpdate(In):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    color: str | None = None
    iteration_id: uuid.UUID | None = None
    description: str | None = None


class TagIdList(In):
    tag_ids: list[uuid.UUID] = []


# ---- 定时计划 ----

class ScheduleOut(BaseModel):
    model_config = ORM
    id: uuid.UUID
    task_id: uuid.UUID
    cron: str
    timezone: str
    enabled: bool
    next_run_at: datetime | None = None
    last_run_at: datetime | None = None
    last_batch_id: uuid.UUID | None = None
    last_status: str | None = None
    last_error: str | None = None
    overlap_skipped: bool = False


class ScheduleIn(In):
    cron: str = Field(min_length=1, max_length=64)
    timezone: str = Field(default="Asia/Shanghai", max_length=64)
    enabled: bool = True


# ---- 人工签名 ----

class SignoffInfo(BaseModel):
    model_config = ORM
    id: uuid.UUID
    case_hash: str
    case_count: int
    note: str | None = None
    signed_at: datetime
    signed_by: int | None = None
    signed_by_name: str | None = None


class TaskSignoffOut(BaseModel):
    signed: bool
    # 签名时的用例集和现在对不上 —— 签名不能再当有效
    stale: bool
    current_case_count: int
    signoff: SignoffInfo | None = None


class SignoffIn(In):
    note: str | None = Field(default=None, max_length=500)


# ---- Webhook ----

class WebhookOut(BaseModel):
    model_config = ORM
    id: uuid.UUID
    system_id: int
    name: str
    kind: str = "generic"
    url: str
    events: list[str]
    include_yaml: bool
    is_active: bool
    # 密钥只回「设没设」，永不回原文
    secret_set: bool = False
    created_by: int | None = None
    created_at: datetime
    last_delivery_at: datetime | None = None
    last_delivery_status: str | None = None


class WebhookCreate(In):
    name: str = Field(min_length=1, max_length=128)
    kind: str = "generic"
    url: str = Field(min_length=8, max_length=500)
    secret: str | None = Field(default=None, max_length=255)
    events: list[str] = Field(min_length=1)
    include_yaml: bool = False
    is_active: bool = True


class WebhookUpdate(In):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    kind: str | None = None
    url: str | None = Field(default=None, min_length=8, max_length=500)
    secret: str | None = Field(default=None, max_length=255)
    events: list[str] | None = None
    include_yaml: bool | None = None
    is_active: bool | None = None


class WebhookDeliveryOut(BaseModel):
    model_config = ORM
    id: uuid.UUID
    event: str
    status: str
    attempts: int
    response_status: int | None = None
    response_snippet: str | None = None
    error: str | None = None
    created_at: datetime
    finished_at: datetime | None = None


class WebhookEventOut(BaseModel):
    event: str
    label: str


# ---- AI 草稿 ----

class AiDraftIn(In):
    """AI 对话草稿。对话原文会落库，敏感值请用 ${{KEY}} 占位符，不要发真实口令。"""

    messages: list[ChatMessage] = []
    yaml: str | None = None
    input: str = ""


class AiDraftOut(BaseModel):
    messages: list[ChatMessage] = []
    yaml: str | None = None
    input: str = ""


# ---- CI 门禁 ----

class GateOut(BaseModel):
    status: str
    passed: bool
    enabled: bool = False
    reasons: list[str] = []
    min_pass_rate: float | None = None
    fail_on_p0: bool = False
    total: int = 0
    passed_cases: int = 0
    failed_cases: int = 0
    not_run: int = 0
    failed_p0: int = 0
    execution_failures: int = 0
    excluded_runs: int = 0
    pass_rate: float | None = None


class CiRunOut(BaseModel):
    batch_id: uuid.UUID
    run_ids: list[uuid.UUID]
    case_count: int = 0
    gate: GateOut | None = None


class CiBatchOut(BaseModel):
    id: uuid.UUID
    status: str
    running: bool = False
    total: int = 0
    passed: int = 0
    failed: int = 0
    excluded_runs: int = 0
    environment_name: str | None = None
    gate: GateOut | None = None


class GateConfigIn(In):
    enabled: bool = False
    min_pass_rate: float | None = Field(default=None, ge=0, le=1)
    fail_on_p0: bool = False


# ---- OpenAPI 导入 / 接口入参绑定 ----

class OpenApiPreviewIn(In):
    spec: str = Field(min_length=2, max_length=10_000_000)


class OpenApiOperationOut(BaseModel):
    id: str
    method: str
    path: str
    summary: str | None = None
    feature: str
    existing: bool = False
    changes: list[str] = []


class OpenApiPreviewOut(BaseModel):
    title: str
    version: str | None = None
    total: int
    existing: int
    operations: list[OpenApiOperationOut] = []


class OpenApiImportIn(OpenApiPreviewIn):
    operation_ids: list[str] | None = None
    # 不传时自动在根级创建「openapi接口导入-日期」
    feature_id: uuid.UUID | None = None
    # 同时生成缺少必填参数的负向用例
    generate_negative: bool = False


class OpenApiImportOut(BaseModel):
    feature_id: uuid.UUID | None = None
    feature_name: str | None = None
    features_created: int = 0
    cases_created: int = 0
    cases_updated: int = 0
    cases_skipped: int = 0


class BindingTargetOut(BaseModel):
    step: int
    target: str
    current: str | None = None
    source: str | None = None


class BindingFieldOut(BaseModel):
    name: str
    label: str
    jsonpath: str | None = None
    step: int = 0
    existing: bool = False


class BindingSourceOut(BaseModel):
    case_id: uuid.UUID
    system_id: int | None = None
    case_name: str
    variables: list[str] = []
    fields: list[BindingFieldOut] = []
    # 旧 OpenAPI 导入用例没有存响应 schema，需要重新导入
    schema_missing: bool = False


class BindingContextOut(BaseModel):
    targets: list[BindingTargetOut] = []
    sources: list[BindingSourceOut] = []


class BindingIn(In):
    step: int = Field(ge=0)
    target: str = Field(min_length=1, max_length=200)
    source: str = Field(min_length=1, max_length=64)
    prefix: str | None = None
    suffix: str | None = None


class BindingCaptureIn(In):
    case_id: uuid.UUID
    step: int = Field(ge=0)
    name: str = Field(min_length=1, max_length=64)
    jsonpath: str = Field(min_length=1, max_length=500)


class BindingsIn(In):
    bindings: list[BindingIn] = []
    captures: list[BindingCaptureIn] = []
