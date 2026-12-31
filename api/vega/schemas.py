"""API 出入参模型。加密字段只写不读（响应永不回显 key）。"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

# claude --effort 全量档位（透传 runner）；Qwen 上游只认 xhigh/medium/low，其余档位走 claude 系/自定义上游
Effort = Literal["low", "medium", "high", "xhigh", "max"]
# 前端「未设置」选项传空串；空串与 null 同义（清除，落到下一级兜底），不能当成非法档位
EffortOpt = Annotated[Effort | None, BeforeValidator(lambda v: v or None)]


def _auto_compact_str(v: object) -> object:
    # API 调用方可能直接传数字 400000；统一转字符串后由路由 normalize_auto_compact 校验
    if isinstance(v, int) and not isinstance(v, bool):
        return str(v)
    return v


# 自动压缩阈值：空串/null = 继承；"auto" 或 >=100000 的整数 tokens（路由里规范化并返回 400）
AutoCompactOpt = Annotated[str | None, BeforeValidator(_auto_compact_str)]

# 研发体系角色：product 认领需求池里的需求并定稿需求文档；dev 在定稿后接管做方案与开发。
# project_lead = 项目总负责人（关注本项目各研发组负责人的汇报，不参与认领门禁）
# pm / tech_lead / qa 目前只作标识与展示，不参与认领门禁
Role = Literal["pm", "product", "tech_lead", "dev", "qa", "project_lead"]

# 能接进方案会话的 EGM 技能；review / review-loop / bootstrap / drift 走独立任务类型，
# 因为它们要么必须零上下文、要么是项目级产物
EGM_SKILL = Literal["brainstorm", "draft", "resolve"]


class LoginIn(BaseModel):
    username: str
    password: str


class TokenOut(BaseModel):
    token: str
    person_id: int
    is_admin: bool
    roles: list[str] = Field(default_factory=list)


class PasswordChangeIn(BaseModel):
    old: str
    new: str = Field(min_length=6, max_length=64)


class PersonIn(BaseModel):
    name: str
    # Vega 登录名；不填时回落到 gitlab_username（兼容旧导入）
    username: str | None = None
    # 内置头像 key；只允许小写字母/数字，空串 = 不设置（杜绝任意 URL / 路径穿越）
    avatar: str | None = Field(default=None, pattern=r"^([a-z0-9]{1,32})?$")
    gitlab_username: str | None = None
    gitlab_email: str | None = None
    password: str | None = None
    is_admin: bool = False
    llm_base_url: str | None = None
    llm_api_key: str | None = None
    llm_model: str | None = None
    llm_effort: EffortOpt = None
    llm_auto_compact: AutoCompactOpt = None
    am_user_key: str | None = None
    roles: list[Role] = Field(default_factory=list)


class PersonUpd(BaseModel):
    name: str | None = None
    username: str | None = None
    avatar: str | None = Field(default=None, pattern=r"^([a-z0-9]{1,32})?$")
    gitlab_username: str | None = None
    gitlab_email: str | None = None
    password: str | None = None
    is_admin: bool | None = None
    llm_base_url: str | None = None
    llm_api_key: str | None = None
    llm_model: str | None = None
    llm_effort: EffortOpt = None
    llm_auto_compact: AutoCompactOpt = None
    am_user_key: str | None = None
    octo_uid: str | None = None
    roles: list[Role] | None = None


class PersonOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    username: str | None = None
    avatar: str | None = None
    gitlab_username: str | None
    gitlab_email: str | None
    octo_uid: str | None
    is_admin: bool
    llm_base_url: str | None
    llm_model: str | None
    llm_effort: str | None
    llm_auto_compact: str | None = None
    has_llm_key: bool = False
    has_am_key: bool = False
    roles: list[str] = Field(default_factory=list)


class LLMTestIn(BaseModel):
    """连接测试的表单覆盖值；留空/未传的字段回落当前用户已保存配置。"""

    llm_base_url: str | None = None
    llm_model: str | None = None
    llm_api_key: str | None = None


class LLMTestOut(BaseModel):
    ok: bool
    latency_ms: int
    model: str | None = None
    error: str | None = None


class GroupIn(BaseModel):
    name: str
    project_id: int | None = None
    gitlab_base_url: str | None = None
    gitlab_token: str | None = None
    gitlab_bot_username: str | None = None
    llm_base_url: str | None = None
    llm_api_key: str | None = None
    llm_model: str | None = None
    llm_effort: EffortOpt = None
    llm_auto_compact: AutoCompactOpt = None
    octo_group_no: str | None = None
    octo_bot_token: str | None = None
    am_team_id: str | None = None
    scan_enabled: bool = True
    auto_webhook: bool = True
    tech_lead_person_ids: list[int] = []


class GroupUpd(GroupIn):
    name: str | None = None  # type: ignore[assignment]
    regenerate_webhook_secret: bool = False


class GroupOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    project_id: int | None = None
    project_name: str | None = None
    gitlab_base_url: str | None
    gitlab_bot_username: str | None = None
    octo_group_no: str | None
    am_team_id: str | None
    scan_enabled: bool
    auto_webhook: bool
    tech_lead_person_ids: list[int] = []
    llm_base_url: str | None
    llm_model: str | None
    llm_effort: str | None
    llm_auto_compact: str | None = None
    has_gitlab_token: bool = False
    has_llm_key: bool = False
    has_octo_bot_token: bool = False


class MemberAdd(BaseModel):
    person_id: int


class MemberAccountIn(BaseModel):
    gitlab_account_id: int | None = None


class GitlabAccountIn(BaseModel):
    base_url: str
    token: str


class GitlabAccountOut(BaseModel):
    id: int
    base_url: str
    gitlab_user_id: int | None = None
    username: str
    name: str = ""
    email: str = ""
    has_token: bool = True


class MemberOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    person_id: int
    person_name: str = ""
    gitlab_username: str | None = None
    gitlab_email: str | None = None
    # 本人在本研发组使用的 GitLab 账号（空 = 未绑定，派发开发任务会被拦）
    gitlab_account_id: int | None = None
    gitlab_account_username: str | None = None
    gitlab_accounts: list[GitlabAccountOut] = []  # 该成员名下可选的本组账号
    octo_uid: str | None
    octo_nickname: str | None
    match_status: str
    match_confidence: float | None
    match_reason: str | None
    manual_lock: bool


class ManualMatchIn(BaseModel):
    octo_uid: str | None = None  # None = 清空解绑


class GitlabMatchIn(BaseModel):
    gitlab_username: str | None = None  # None = 清空解绑


class ProjectIn(BaseModel):
    name: str
    code: str | None = None
    octo_group_no: str | None = None
    leader_person_ids: list[int] = []


class ProjectUpd(BaseModel):
    name: str | None = None
    code: str | None = None
    octo_group_no: str | None = None
    leader_person_ids: list[int] | None = None


class ProjectOut(BaseModel):
    id: int
    name: str
    code: str | None = None
    octo_group_no: str | None = None
    leader_person_ids: list[int] = []
    group_ids: list[int] = []


class SystemIn(BaseModel):
    group_id: int
    gitlab_project_id: int
    path: str
    name: str
    code_prefix: str = Field(min_length=1, max_length=12)
    default_branch: str = "master"
    dev_base_branch: str | None = None
    mr_target_branch: str = "nightly"
    tech_lead_person_ids: list[int] = []
    owner_person_ids: list[int] = []
    qa_owner_person_ids: list[int] = []
    audit_prefixes: list[str] | None = None
    auto_approve_prefixes: list[str] | None = None
    # 部署触发测试：GitLab 环境 → QA 环境映射；空 = 关闭
    deploy_env_map: list[dict] | None = None
    deploy_refs: list[str] | None = None
    auto_deploy: bool = True
    # 微调预览配置 JSON（frontend/backend/test_cmd）；空 = 仓库 .vega/preview.json / 自动识别
    preview_config: dict | None = None
    # 建项目时一次性动作：立刻投 EGM bootstrap（不落库，所以不需要迁移）
    run_egm_bootstrap: bool = False


class SystemUpd(BaseModel):
    path: str | None = None
    name: str | None = None
    code_prefix: str | None = None
    default_branch: str | None = None
    dev_base_branch: str | None = None
    mr_target_branch: str | None = None
    tech_lead_person_ids: list[int] | None = None
    owner_person_ids: list[int] | None = None
    qa_owner_person_ids: list[int] | None = None
    audit_prefixes: list[str] | None = None
    auto_approve_prefixes: list[str] | None = None
    deploy_env_map: list[dict] | None = None
    deploy_refs: list[str] | None = None
    auto_deploy: bool | None = None
    am_team_id: str | None = None
    am_agent_id: str | None = None
    preview_config: dict | None = None


class SystemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    group_id: int
    gitlab_project_id: int
    path: str
    name: str
    code_prefix: str
    default_branch: str
    dev_base_branch: str | None = None
    mr_target_branch: str
    tech_lead_person_ids: list[int] = []
    owner_person_ids: list[int] = []
    qa_owner_person_ids: list[int] = []
    audit_prefixes: list[str] | None = None
    auto_approve_prefixes: list[str] | None = None
    deploy_env_map: list[dict] | None = None
    deploy_refs: list[str] | None = None
    auto_deploy: bool = True
    am_team_id: str | None = None
    am_agent_id: str | None = None
    preview_config: dict | None = None
    # 当前登录人是否可编辑该系统（管理员 / 系统负责人 / 技术负责人 / 测试负责人）
    can_edit: bool = False


class RequirementIn(BaseModel):
    # 主系统：编号前缀、认领权限、任务默认归属都取它
    system_id: int
    # 关联仓库（不含主系统）：同一需求要一起改的其它仓，必须与主系统同研发组
    system_ids: list[int] = Field(default_factory=list, max_length=20)
    title: str
    description: str | None = None
    req_type: Literal["requirement", "bug"] = "requirement"


class RequirementUpdate(BaseModel):
    """部分字段更新；未传的字段保持原值，传 null 表示清空。"""

    title: str | None = None
    description: str | None = None
    # None = 不改；[] = 清空关联仓（只允许定稿前改）
    system_ids: list[int] | None = Field(default=None, max_length=20)


class RequirementSystemOut(BaseModel):
    id: int
    name: str | None = None
    path: str | None = None
    # primary（主仓）/ related（关联仓）
    role: str = "related"


class RequirementTagsIn(BaseModel):
    tags: list[str] = Field(default_factory=list, max_length=20)


class RequirementTaskIn(BaseModel):
    """手工建任务的落点仓库；空 = 主仓（保持单仓需求的旧行为）。"""

    system_id: int | None = None


class RequirementOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    system_id: int
    project_name: str | None = None
    # 全部关联仓库（主仓在首位）；老前端只读 system_id/project_name 不受影响
    systems: list[RequirementSystemOut] = Field(default_factory=list)
    # 关联仓（不含主系统），与 RequirementIn.system_ids 同口径
    system_ids: list[int] = Field(default_factory=list)
    # 定稿方案对每个仓的覆盖与是否需迭代：[{system_id, path, role, covered, needs_iteration}]
    plan_coverage: list[dict] = Field(default_factory=list)
    code: str
    title: str
    description: str | None
    req_type: str = "requirement"
    status: str
    # formal（正式）/ iterating（迭代中）：已上线自动算正式
    iteration_status: str = "iterating"
    tags: list[str] = Field(default_factory=list)
    claimant_id: int | None
    claimant_name: str | None = None
    # 需求提出人：产品认领并定稿后留痕在此，认领权移交开发
    proposer_id: int | None = None
    proposer_name: str | None = None
    plan_md: str | None
    created_at: str | None = None
    # Bug 反馈链：父需求（上一轮）与轮次（0=非反馈单）
    parent_requirement_id: int | None = None
    bug_round: int = 0
    # 按系统快照的迭代分支 {"<system_id>": "branch"}
    iteration_branches: dict = Field(default_factory=dict)
    # 当前登录人能否打开详情（被他人认领后为 false，列表里只给只读摘要）
    can_open: bool = True
    # 当前登录人此刻能否认领（池中 + 该阶段要求的角色）
    can_claim: bool = False


class BugFeedbackIn(BaseModel):
    content: str = Field(min_length=1)
    title: str | None = Field(default=None, max_length=200)


class PlanMessageIn(BaseModel):
    content: str = Field(min_length=1)
    # 先调附件上传接口拿 id，再随消息一起提交；未发消息的附件不会被 runner 看到
    attachment_ids: list[int] = Field(default_factory=list)
    # 缺省按需求文档是否定稿推导；显式传值必须与当前阶段一致
    mode: Literal["requirement", "plan"] | None = None
    # 输入框里选的团队/专家；空 = 不使用 AM（不回退项目/研发组配置）。每轮随请求头切换
    team_id: str | None = None
    agent_id: str | None = None
    # EGM 设计模式：本轮由哪个技能接管（只在方案模式可用）。空 = 普通方案对话
    egm: EGM_SKILL | None = None
    # egm=resolve 时引用哪一份评审报告；空 = 取该需求最新一份已完成的评审
    review_id: int | None = None
    # claude 的权限模式，逐轮生效：default=对话（工具仍受只读白名单约束）、plan=先调研再出计划；
    # acceptEdits / bypassPermissions 会放开写与任意命令，可能改动共享基线仓库
    permission_mode: Literal["default", "plan", "acceptEdits", "bypassPermissions"] = "default"
    # 思考级别：空 = 跟随解析链（人员 → 研发组 → 平台默认），显式传值只覆盖本轮
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None


class PlanReviewIn(BaseModel):
    """发起方案评审：指定被评审的方案版本；缺省用最新定稿方案。

    mode: light = 单评委一轮直评；egm = 完整 Goldfish 多评委评审。
    """

    plan_version_id: int | None = None
    mode: str = "light"


class PlanReviewProgress(BaseModel):
    """评审运行进度：由后端按 runner_task + plan_event 实时计算，前端只展示不推算。"""

    # queued / preparing / running / stalled / done / incomplete / failed / cancelled
    phase: str
    task_status: str | None = None
    elapsed_seconds: int = 0
    started_at: str | None = None
    last_activity_at: str | None = None
    events_count: int = 0
    tool_calls: int = 0
    last_event: dict | None = None
    # 运行中长时间没有新事件，或 runner 心跳超时
    stalled: bool = False
    stalled_for_seconds: int | None = None
    runner_online: bool | None = None
    heartbeat_at: str | None = None


class PlanReviewEventOut(BaseModel):
    seq: int
    kind: str
    subtype: str | None = None
    tool: str | None = None
    text: str = ""
    is_error: bool = False
    at: str | None = None


class PlanReviewOut(BaseModel):
    id: int
    requirement_id: int
    plan_version_id: int | None = None
    status: str
    report_md: str | None = None
    blockers: int = 0
    # 结构化条目：title / severity / scope / description / recommendation
    findings: list[dict] = Field(default_factory=list)
    # 评审模式：light 单评委直评 / egm 完整多评委；从 runner_task.payload.review_mode 来
    mode: str | None = None
    runner_task_id: int | None = None
    created_at: str | None = None
    updated_at: str | None = None
    progress: PlanReviewProgress | None = None


class PlanReviewEventsOut(BaseModel):
    review_id: int
    status: str
    events: list[PlanReviewEventOut] = Field(default_factory=list)


class EgmJobIn(BaseModel):
    """项目级 EGM 任务：bootstrap 生成 README 树，drift 出设计-代码漂移报告。"""

    kind: Literal["bootstrap", "drift"]


class EgmReportOut(BaseModel):
    id: int
    system_id: int
    kind: str
    status: str
    report_md: str | None = None
    branch: str | None = None
    mr_url: str | None = None
    created_at: str | None = None
    updated_at: str | None = None


class PlanClearIn(BaseModel):
    mode: Literal["requirement", "plan"]


class RequirementDocIn(BaseModel):
    """AI 给出的需求文档正文（已去掉标记，人点「采用为文档」时提交）。"""

    content: str = Field(min_length=1)


class PlanVersionIn(BaseModel):
    """人点「采用此方案」时提交的方案正文（已是标记内的纯 md）。"""

    content: str = Field(min_length=1)


class PlanMessageOut(BaseModel):
    id: int
    role: str
    content: str
    created_at: str


class DevTaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    requirement_id: int
    # 任务所属仓库；NULL 是加列前的旧任务，按需求的 system_id 理解
    system_id: int | None = None
    system_name: str | None = None
    code: str
    title: str | None = None
    scope: str | None = None
    status: str
    creator_id: int
    branch: str | None
    mr_iid: int | None
    mr_url: str | None = None
    runner_name: str | None = None
    error: str | None
    # 派发失败的原因（例如未绑定 GitLab 账号）；有值说明任务还在 pending
    dispatch_error: str | None = None
    # 自动重试次数（仅可恢复失败）；耗尽后保持 failed，原因见 error
    retry_count: int = 0
    created_at: str | None = None
    # 任务本身在池子里人人可见，但详情里的需求文档/方案只有认领人能看
    can_open: bool = True


class NodeCreateIn(BaseModel):
    name: str


class NodeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    status: str
    last_heartbeat: str | None = None
    running_tasks: int = 0  # 该节点执行中的任务数（= claude 进程数）
    running_by_type: dict[str, int] = Field(default_factory=dict)  # 按 runner_task.type 分桶


class TaskEventIn(BaseModel):
    events: list[dict]


class TaskResultIn(BaseModel):
    status: str  # done / failed
    error: str | None = None
    data: dict = {}


class MatchRunOut(BaseModel):
    stats: dict


class ScanOut(BaseModel):
    projects_added: int = 0
    webhooks_added: int = 0
    error: str | None = None


class FineTuneAnnotation(BaseModel):
    """页面元素/接口标注（结构见方案第 7 节；字段宽松，未知字段保留）。"""

    model_config = ConfigDict(extra="allow")

    kind: str | None = None  # element / api
    route: str | None = None
    url: str | None = None
    selector: str | None = None
    xpath: str | None = None
    tag: str | None = None
    text: str | None = None
    outer_html: str | None = None
    rect: dict | None = None
    viewport: dict | None = None
    screenshot: str | None = None
    note: str | None = None
    # 接口标注
    method: str | None = None
    path: str | None = None
    request_body: Any = None
    expected: str | None = None
    actual: str | None = None
    status: int | None = None
    log_excerpt: str | None = None


class FineTuneThreadIn(BaseModel):
    title: str | None = None
    system_ids: list[int] | None = None


class FineTuneMessageIn(BaseModel):
    content: str = Field(min_length=1)
    annotations: list[FineTuneAnnotation] = Field(default_factory=list)
    attachment_ids: list[int] = Field(default_factory=list)
    system_ids: list[int] = Field(default_factory=list)


class FineTunePreviewIn(BaseModel):
    kind: Literal["frontend", "backend"] = "frontend"
    system_id: int | None = None


class FineTuneApiCallIn(BaseModel):
    system_id: int | None = None
    method: str = "GET"
    path: str = "/"
    query: dict | str | None = None
    headers: dict[str, str] | None = None
    body: Any = None
    timeout_s: float = 30.0
