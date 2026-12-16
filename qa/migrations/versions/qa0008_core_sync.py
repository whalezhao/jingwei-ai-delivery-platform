"""同步 aster-qa 核心增量：特性树、用例版本、执行编排、签章、环境 code。

Revision ID: qa0008coresync
Revises: qa0007debugcache

一批同源改动，按依赖顺序落在一个版本里：拆成多个 revision 只是多几次全表扫描，
对生产库没有好处；每个步骤都自带存在性守卫，重复执行与全新库都能过。

与 aster 原迁移的差异（经纬适配）：
- 归属维度用 system_id（vega dev_system）而不是 project_id / team_id；
- 人员外键用 person.id（int）而不是 users.id（uuid）；
- 约束与索引一律 qa_ 前缀，避免与 vega 自己的同名对象冲突；
- teams / users / oauth / api_tokens / webhooks / 禅道 / 项目文件等属于
  aster 平台自身或未迁移模块，这里不建。
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID

revision = "qa0008coresync"
down_revision = "qa0007debugcache"
branch_labels = None
depends_on = None

DEFAULT_CODE = "default"
CODE_MAX_LEN = 96


def _insp():
    return sa.inspect(op.get_bind())


def _tables() -> set[str]:
    return set(_insp().get_table_names())


def _cols(table: str) -> set[str]:
    if table not in _tables():
        return set()
    return {c["name"] for c in _insp().get_columns(table)}


def _indexes(table: str) -> set[str]:
    return {i["name"] for i in _insp().get_indexes(table)}


def _uniques(table: str) -> set[str]:
    return {
        c["name"]
        for c in _insp().get_unique_constraints(table)
        if c.get("name")
    }


def _fks(table: str) -> set[str]:
    return {c["name"] for c in _insp().get_foreign_keys(table) if c.get("name")}


def _fk_on(table: str, column: str) -> bool:
    """全新库由 create_all 建的外键名字不由我们决定，只能按列判断。"""
    if table not in _tables():
        return False
    return any(
        fk.get("constrained_columns") == [column]
        for fk in _insp().get_foreign_keys(table)
    )


def _checks(table: str) -> set[str]:
    return {c["name"] for c in _insp().get_check_constraints(table) if c.get("name")}


def _add_column(table: str, column: sa.Column) -> None:
    if table not in _tables() or column.name in _cols(table):
        return
    op.add_column(table, column)


def _create_index(table: str, name: str, cols: list[str], **kw) -> None:
    if table not in _tables() or name in _indexes(table):
        return
    op.create_index(name, table, cols, **kw)


def _drop_constraint(table: str, name: str, *, kind: str) -> None:
    """kind: unique / check。"""
    if table not in _tables():
        return
    existing = _uniques(table) if kind == "unique" else _checks(table)
    if name not in existing:
        return
    op.drop_constraint(name, table, type_=kind)


# ------------------------------------------------------------------ 迁移步骤


def _features_hierarchy() -> None:
    """特性树：parent_id 自引用 + 同级重名约束取代整项目重名。"""
    if "qa_features" not in _tables():
        return
    _add_column(
        "qa_features",
        sa.Column("parent_id", PGUUID(as_uuid=True), nullable=True),
    )
    if "parent_id" in _cols("qa_features") and not _fk_on("qa_features", "parent_id"):
        op.create_foreign_key(
            "fk_qa_features_parent",
            "qa_features",
            "qa_features",
            ["parent_id"],
            ["id"],
        )
    _create_index("qa_features", "ix_qa_features_parent", ["parent_id"])
    _drop_constraint("qa_features", "uq_qa_features_system_name", kind="unique")
    if "uq_qa_features_root_name" not in _indexes("qa_features"):
        op.create_index(
            "uq_qa_features_root_name",
            "qa_features",
            ["system_id", "name"],
            unique=True,
            postgresql_where=sa.text("parent_id IS NULL"),
        )
    if "uq_qa_features_sibling_name" not in _indexes("qa_features"):
        op.create_index(
            "uq_qa_features_sibling_name",
            "qa_features",
            ["system_id", "parent_id", "name"],
            unique=True,
            postgresql_where=sa.text("parent_id IS NOT NULL"),
        )
    _add_column(
        "qa_features", sa.Column("requirement_ids", sa.String(255), nullable=True)
    )
    _add_column("qa_features", sa.Column("updated_by", sa.Integer()))
    if "updated_by" in _cols("qa_features") and not _fk_on("qa_features", "updated_by"):
        op.create_foreign_key(
            "fk_qa_features_updated_by",
            "qa_features",
            "person",
            ["updated_by"],
            ["id"],
            ondelete="SET NULL",
        )
    if "updated_by" in _cols("qa_features"):
        op.execute(
            "UPDATE qa_features SET updated_by = created_by WHERE updated_by IS NULL"
        )


def _test_case_versions_columns() -> None:
    _add_column(
        "qa_test_cases",
        sa.Column(
            "updated_by",
            sa.Integer(),
            sa.ForeignKey(
                "person.id", ondelete="SET NULL", name="fk_qa_test_cases_updated_by"
            ),
            nullable=True,
        ),
    )
    if "updated_by" in _cols("qa_test_cases"):
        op.execute(
            "UPDATE qa_test_cases SET updated_by = created_by WHERE updated_by IS NULL"
        )


def _test_tasks_gate() -> None:
    _add_column("qa_test_tasks", sa.Column("environment_code", sa.String(96)))
    _add_column(
        "qa_test_tasks",
        sa.Column(
            "gate_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    _add_column(
        "qa_test_tasks", sa.Column("gate_min_pass_rate", sa.Numeric(6, 4))
    )
    _add_column(
        "qa_test_tasks",
        sa.Column(
            "gate_fail_on_p0",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    if "ck_qa_test_tasks_gate_min_pass_rate" not in _checks("qa_test_tasks"):
        op.create_check_constraint(
            "ck_qa_test_tasks_gate_min_pass_rate",
            "qa_test_tasks",
            "gate_min_pass_rate IS NULL OR (gate_min_pass_rate >= 0 AND gate_min_pass_rate <= 1)",
        )


def _environment_codes() -> None:
    """环境 code：稳定标识，供任务与外部触发引用（名字可改，code 不改）。"""
    if "qa_project_environments" not in _tables():
        return
    _add_column("qa_project_environments", sa.Column("code", sa.String(CODE_MAX_LEN)))
    _add_column("qa_project_environments", sa.Column("proxy_url", sa.String(512)))

    bind = op.get_bind()
    rows = bind.execute(
        sa.text(
            "SELECT id, project_id, name, is_default, code FROM qa_project_environments"
        )
    ).fetchall()
    used: dict = {}
    for row in rows:
        if row.code:
            used.setdefault(row.project_id, set()).add(row.code)
    for row in rows:
        if row.code:
            continue
        project_used = used.setdefault(row.project_id, set())
        if row.is_default:
            code = DEFAULT_CODE
        else:
            base = (row.name or "").strip() or DEFAULT_CODE
            code = base[:CODE_MAX_LEN]
            if code == DEFAULT_CODE and not row.is_default:
                code = f"env-{str(row.id)[:8]}"
            if code in project_used:
                code = f"{base[: CODE_MAX_LEN - 9]}-{str(row.id)[:8]}"
        project_used.add(code)
        bind.execute(
            sa.text("UPDATE qa_project_environments SET code = :code WHERE id = :id"),
            {"code": code, "id": row.id},
        )

    nulls = bind.execute(
        sa.text("SELECT count(*) FROM qa_project_environments WHERE code IS NULL")
    ).scalar()
    if not nulls:
        op.alter_column(
            "qa_project_environments",
            "code",
            existing_type=sa.String(CODE_MAX_LEN),
            nullable=False,
        )
    if "uq_qa_project_environments_code" not in _uniques("qa_project_environments"):
        op.create_unique_constraint(
            "uq_qa_project_environments_code",
            "qa_project_environments",
            ["project_id", "code"],
        )

    # 任务上的环境 code：按环境名回填；解析不到就留空，交给下一次保存重算。
    if "qa_test_tasks" in _tables() and "environment_code" in _cols("qa_test_tasks"):
        bind.execute(
            sa.text(
                """
                UPDATE qa_test_tasks t
                   SET environment_code = COALESCE(
                        (SELECT e.code FROM qa_project_environments e
                          WHERE e.name = t.environment_name
                          ORDER BY e.is_default DESC, e.id
                          LIMIT 1),
                        CASE WHEN t.environment_name IS NULL
                                   OR t.environment_name = ''
                                   OR t.environment_name = '默认'
                             THEN 'default' END)
                 WHERE t.environment_code IS NULL
                """
            )
        )


def _environment_variable_modes() -> None:
    _add_column(
        "qa_project_environment_variables",
        sa.Column(
            "value_mode",
            sa.String(16),
            nullable=False,
            server_default=sa.text("'fixed'"),
        ),
    )
    _add_column(
        "qa_project_environment_variables", sa.Column("random_length", sa.Integer())
    )
    if (
        "ck_qa_project_environment_variables_value_mode"
        not in _checks("qa_project_environment_variables")
    ):
        op.create_check_constraint(
            "ck_qa_project_environment_variables_value_mode",
            "qa_project_environment_variables",
            "value_mode IN ('fixed', 'random_string', 'random_number')",
        )
    if (
        "ck_qa_project_environment_variables_random_length"
        not in _checks("qa_project_environment_variables")
    ):
        op.create_check_constraint(
            "ck_qa_project_environment_variables_random_length",
            "qa_project_environment_variables",
            "(value_mode = 'fixed' AND random_length IS NULL)"
            " OR (value_mode <> 'fixed' AND random_length BETWEEN 1 AND 128)",
        )


def _task_case_flow_columns() -> None:
    _add_column(
        "qa_task_cases",
        sa.Column("is_flow_node", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    _add_column("qa_task_cases", sa.Column("condition", JSONB))
    _add_column(
        "qa_task_cases",
        sa.Column("repeat_count", sa.Integer(), nullable=False, server_default="1"),
    )


def _run_orchestration_columns() -> None:
    _add_column(
        "qa_runs",
        sa.Column("run_kind", sa.String(16), nullable=False, server_default="shard"),
    )
    for name in (
        "flow_inputs",
        "flow_outputs",
        "condition",
        "case_versions",
    ):
        _add_column("qa_runs", sa.Column(name, JSONB))
    _add_column("qa_runs", sa.Column("flow_inputs_ready", sa.Boolean(), nullable=False, server_default=sa.text("true")))
    _add_column("qa_runs", sa.Column("condition_passed", sa.Boolean()))
    _add_column("qa_runs", sa.Column("loop_index", sa.Integer()))
    _add_column("qa_runs", sa.Column("loop_total", sa.Integer()))
    _add_column("qa_runs", sa.Column("retry_of_run_id", PGUUID(as_uuid=True)))
    _add_column(
        "qa_runs", sa.Column("report_purged_at", sa.DateTime(timezone=True))
    )
    if "retry_of_run_id" in _cols("qa_runs") and not _fk_on("qa_runs", "retry_of_run_id"):
        op.create_foreign_key(
            "fk_qa_runs_retry_of",
            "qa_runs",
            "qa_runs",
            ["retry_of_run_id"],
            ["id"],
            ondelete="SET NULL",
        )
    _create_index("qa_runs", "ix_qa_runs_retry_of", ["retry_of_run_id"])

    # 状态枚举扩容：blocked（依赖不满足）/ skipped（条件不成立）
    if "ck_qa_runs_status" in _checks("qa_runs"):
        op.drop_constraint("ck_qa_runs_status", "qa_runs", type_="check")
    op.create_check_constraint(
        "ck_qa_runs_status",
        "qa_runs",
        "status IN ('queued', 'preparing', 'running', 'parsing', 'succeeded', "
        "'failed', 'cancelled', 'timed_out', 'blocked', 'skipped')",
    )
    if "ck_qa_runs_kind" not in _checks("qa_runs"):
        op.create_check_constraint(
            "ck_qa_runs_kind", "qa_runs", "run_kind IN ('shard', 'flow', 'debug')"
        )


def _case_result_versions() -> None:
    _add_column(
        "qa_case_results", sa.Column("test_case_version_id", PGUUID(as_uuid=True))
    )
    _add_column("qa_case_results", sa.Column("test_case_version_no", sa.Integer()))
    _add_column("qa_case_results", sa.Column("blocked_reason", sa.String(255)))
    if "test_case_version_id" in _cols("qa_case_results") and not _fk_on(
        "qa_case_results", "test_case_version_id"
    ):
        op.create_foreign_key(
            "fk_qa_case_results_test_case_version",
            "qa_case_results",
            "qa_test_case_versions",
            ["test_case_version_id"],
            ["id"],
            ondelete="SET NULL",
        )
    _create_index(
        "qa_case_results", "ix_qa_case_results_version", ["test_case_version_id"]
    )


def _run_batch_trigger_and_gate() -> None:
    _add_column("qa_run_batches", sa.Column("gate_status", sa.String(16)))
    _add_column("qa_run_batches", sa.Column("gate_detail", JSONB))
    # vega 原有 requirement/deployment 必须保留，和 aster 的取值取并集
    if "ck_qa_run_batches_trigger" in _checks("qa_run_batches"):
        op.drop_constraint("ck_qa_run_batches_trigger", "qa_run_batches", type_="check")
    op.create_check_constraint(
        "ck_qa_run_batches_trigger",
        "qa_run_batches",
        "trigger IN ('manual', 'regression', 'rerun', 'requirement', "
        "'deployment', 'schedule', 'ci')",
    )


def _new_tables() -> None:
    tables = _tables()
    if "qa_task_case_dependencies" not in tables:
        op.create_table(
            "qa_task_case_dependencies",
            sa.Column("task_id", PGUUID(as_uuid=True), nullable=False),
            sa.Column("case_id", PGUUID(as_uuid=True), nullable=False),
            sa.Column("depends_on_case_id", PGUUID(as_uuid=True), nullable=False),
            sa.ForeignKeyConstraint(
                ["task_id", "case_id"],
                ["qa_task_cases.task_id", "qa_task_cases.case_id"],
                ondelete="CASCADE",
                name="fk_qa_task_case_dependencies_case",
            ),
            sa.ForeignKeyConstraint(
                ["task_id", "depends_on_case_id"],
                ["qa_task_cases.task_id", "qa_task_cases.case_id"],
                ondelete="CASCADE",
                name="fk_qa_task_case_dependencies_dep",
            ),
            sa.CheckConstraint(
                "case_id <> depends_on_case_id", name="ck_qa_task_case_dependencies_no_self"
            ),
            sa.PrimaryKeyConstraint(
                "task_id", "case_id", "depends_on_case_id", name="qa_task_case_dependencies_pkey"
            ),
        )
        op.create_index(
            "ix_qa_task_case_dependencies_task",
            "qa_task_case_dependencies",
            ["task_id"],
        )

    if "qa_run_dependencies" not in tables:
        op.create_table(
            "qa_run_dependencies",
            sa.Column("run_id", PGUUID(as_uuid=True), nullable=False),
            sa.Column("depends_on_run_id", PGUUID(as_uuid=True), nullable=False),
            sa.ForeignKeyConstraint(
                ["run_id"],
                ["qa_runs.id"],
                ondelete="CASCADE",
                name="fk_qa_run_dependencies_run",
            ),
            sa.ForeignKeyConstraint(
                ["depends_on_run_id"],
                ["qa_runs.id"],
                ondelete="CASCADE",
                name="fk_qa_run_dependencies_dep",
            ),
            sa.CheckConstraint(
                "run_id <> depends_on_run_id", name="ck_qa_run_dependencies_no_self"
            ),
            sa.PrimaryKeyConstraint(
                "run_id", "depends_on_run_id", name="qa_run_dependencies_pkey"
            ),
        )
        op.create_index(
            "ix_qa_run_dependencies_dep", "qa_run_dependencies", ["depends_on_run_id"]
        )

    if "qa_task_signoffs" not in tables:
        op.create_table(
            "qa_task_signoffs",
            sa.Column("id", PGUUID(as_uuid=True), nullable=False),
            sa.Column("task_id", PGUUID(as_uuid=True), nullable=False),
            sa.Column("case_hash", sa.String(64), nullable=False),
            sa.Column("case_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("note", sa.Text()),
            sa.Column("signed_by", sa.Integer()),
            sa.Column(
                "signed_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("now()"),
            ),
            sa.Column("revoked_at", sa.DateTime(timezone=True)),
            sa.Column("revoked_by", sa.Integer()),
            sa.ForeignKeyConstraint(
                ["task_id"],
                ["qa_test_tasks.id"],
                ondelete="CASCADE",
                name="fk_qa_task_signoffs_task",
            ),
            sa.ForeignKeyConstraint(
                ["signed_by"],
                ["person.id"],
                ondelete="SET NULL",
                name="fk_qa_task_signoffs_signed_by",
            ),
            sa.ForeignKeyConstraint(
                ["revoked_by"],
                ["person.id"],
                ondelete="SET NULL",
                name="fk_qa_task_signoffs_revoked_by",
            ),
            sa.PrimaryKeyConstraint("id", name="qa_task_signoffs_pkey"),
        )
        op.create_index("ix_qa_task_signoffs_task", "qa_task_signoffs", ["task_id"])

    if "qa_batch_report_signoffs" not in tables:
        op.create_table(
            "qa_batch_report_signoffs",
            sa.Column("id", PGUUID(as_uuid=True), nullable=False),
            sa.Column("batch_id", PGUUID(as_uuid=True), nullable=False),
            sa.Column("report_hash", sa.String(64), nullable=False),
            sa.Column("case_count", sa.Integer(), nullable=False),
            sa.Column("passed", sa.Integer(), nullable=False),
            sa.Column("failed", sa.Integer(), nullable=False),
            sa.Column("note", sa.Text()),
            sa.Column("signed_by", sa.Integer()),
            sa.Column(
                "signed_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("now()"),
            ),
            sa.Column("revoked_at", sa.DateTime(timezone=True)),
            sa.Column("revoked_by", sa.Integer()),
            sa.ForeignKeyConstraint(
                ["batch_id"],
                ["qa_run_batches.id"],
                ondelete="CASCADE",
                name="fk_qa_batch_report_signoffs_batch",
            ),
            sa.ForeignKeyConstraint(
                ["signed_by"],
                ["person.id"],
                ondelete="SET NULL",
                name="fk_qa_batch_report_signoffs_signed_by",
            ),
            sa.ForeignKeyConstraint(
                ["revoked_by"],
                ["person.id"],
                ondelete="SET NULL",
                name="fk_qa_batch_report_signoffs_revoked_by",
            ),
            sa.PrimaryKeyConstraint("id", name="qa_batch_report_signoffs_pkey"),
        )
        op.create_index(
            "ix_qa_batch_report_signoffs_batch",
            "qa_batch_report_signoffs",
            ["batch_id"],
        )

    if "qa_environment_probes" not in tables:
        op.create_table(
            "qa_environment_probes",
            sa.Column("id", PGUUID(as_uuid=True), nullable=False),
            sa.Column("environment_id", PGUUID(as_uuid=True), nullable=False),
            sa.Column("url", sa.String(2048), nullable=False),
            sa.Column("proxy_url", sa.String(512)),
            sa.Column(
                "requested_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("now()"),
            ),
            sa.Column("claimed_at", sa.DateTime(timezone=True)),
            sa.Column("finished_at", sa.DateTime(timezone=True)),
            sa.Column("ok", sa.Boolean()),
            sa.Column("http_status", sa.Integer()),
            sa.Column("title", sa.String(300)),
            sa.Column("body_len", sa.Integer()),
            sa.Column("error", sa.String(400)),
            sa.Column("message", sa.String(400)),
            sa.Column("worker_id", sa.String(64)),
            sa.ForeignKeyConstraint(
                ["environment_id"],
                ["qa_project_environments.id"],
                ondelete="CASCADE",
                name="fk_qa_environment_probes_environment",
            ),
            sa.PrimaryKeyConstraint("id", name="qa_environment_probes_pkey"),
        )
        op.create_index(
            "ix_qa_environment_probes_pending",
            "qa_environment_probes",
            ["environment_id", "requested_at"],
        )
        op.create_index(
            "ix_qa_environment_probes_done",
            "qa_environment_probes",
            ["environment_id", "finished_at"],
        )


def upgrade() -> None:
    _features_hierarchy()
    _test_case_versions_columns()
    _test_tasks_gate()
    _environment_codes()
    _environment_variable_modes()
    _task_case_flow_columns()
    _run_orchestration_columns()
    _case_result_versions()
    _run_batch_trigger_and_gate()
    _new_tables()


def downgrade() -> None:
    """回滚只删本次新增的对象。

    注意：一旦开始用特性树 / 条件执行 / 签章，回滚会丢掉这些数据；
    回滚前应先备份，且环境 code 的唯一约束可能因手工改过 code 而重建失败。
    """
    bind = op.get_bind()
    for table in (
        "qa_environment_probes",
        "qa_batch_report_signoffs",
        "qa_task_signoffs",
        "qa_run_dependencies",
        "qa_task_case_dependencies",
    ):
        if table in _tables():
            op.drop_table(table)

    if "ck_qa_run_batches_trigger" in _checks("qa_run_batches"):
        op.drop_constraint("ck_qa_run_batches_trigger", "qa_run_batches", type_="check")
    op.create_check_constraint(
        "ck_qa_run_batches_trigger",
        "qa_run_batches",
        "trigger IN ('manual', 'regression', 'rerun', 'requirement', 'deployment')",
    )
    for name in ("gate_status", "gate_detail"):
        if name in _cols("qa_run_batches"):
            op.drop_column("qa_run_batches", name)

    if "ix_qa_case_results_version" in _indexes("qa_case_results"):
        op.drop_index("ix_qa_case_results_version", table_name="qa_case_results")
    if "fk_qa_case_results_test_case_version" in _fks("qa_case_results"):
        op.drop_constraint(
            "fk_qa_case_results_test_case_version", "qa_case_results", type_="foreignkey"
        )
    for name in ("test_case_version_id", "test_case_version_no", "blocked_reason"):
        if name in _cols("qa_case_results"):
            op.drop_column("qa_case_results", name)

    if "ix_qa_runs_retry_of" in _indexes("qa_runs"):
        op.drop_index("ix_qa_runs_retry_of", table_name="qa_runs")
    if "fk_qa_runs_retry_of" in _fks("qa_runs"):
        op.drop_constraint("fk_qa_runs_retry_of", "qa_runs", type_="foreignkey")
    for name in (
        "run_kind",
        "flow_inputs",
        "flow_outputs",
        "flow_inputs_ready",
        "condition",
        "condition_passed",
        "loop_index",
        "loop_total",
        "case_versions",
        "retry_of_run_id",
        "report_purged_at",
    ):
        if name in _cols("qa_runs"):
            op.drop_column("qa_runs", name)
    if "ck_qa_runs_kind" in _checks("qa_runs"):
        op.drop_constraint("ck_qa_runs_kind", "qa_runs", type_="check")
    if "ck_qa_runs_status" in _checks("qa_runs"):
        op.drop_constraint("ck_qa_runs_status", "qa_runs", type_="check")
    op.create_check_constraint(
        "ck_qa_runs_status",
        "qa_runs",
        "status IN ('queued', 'preparing', 'running', 'parsing', 'succeeded', "
        "'failed', 'cancelled', 'timed_out')",
    )

    for name in ("is_flow_node", "condition", "repeat_count"):
        if name in _cols("qa_task_cases"):
            op.drop_column("qa_task_cases", name)

    for name in (
        "ck_qa_project_environment_variables_value_mode",
        "ck_qa_project_environment_variables_random_length",
    ):
        if name in _checks("qa_project_environment_variables"):
            op.drop_constraint(
                name, "qa_project_environment_variables", type_="check"
            )
    for name in ("value_mode", "random_length"):
        if name in _cols("qa_project_environment_variables"):
            op.drop_column("qa_project_environment_variables", name)

    if "uq_qa_project_environments_code" in _uniques("qa_project_environments"):
        op.drop_constraint(
            "uq_qa_project_environments_code", "qa_project_environments", type_="unique"
        )
    for name in ("code", "proxy_url"):
        if name in _cols("qa_project_environments"):
            op.drop_column("qa_project_environments", name)

    if "ck_qa_test_tasks_gate_min_pass_rate" in _checks("qa_test_tasks"):
        op.drop_constraint(
            "ck_qa_test_tasks_gate_min_pass_rate", "qa_test_tasks", type_="check"
        )
    for name in (
        "environment_code",
        "gate_enabled",
        "gate_min_pass_rate",
        "gate_fail_on_p0",
    ):
        if name in _cols("qa_test_tasks"):
            op.drop_column("qa_test_tasks", name)

    if "fk_qa_test_cases_updated_by" in _fks("qa_test_cases"):
        op.drop_constraint("fk_qa_test_cases_updated_by", "qa_test_cases", type_="foreignkey")
    if "updated_by" in _cols("qa_test_cases"):
        op.drop_column("qa_test_cases", "updated_by")

    if "uq_qa_features_sibling_name" in _indexes("qa_features"):
        op.drop_index("uq_qa_features_sibling_name", table_name="qa_features")
    if "uq_qa_features_root_name" in _indexes("qa_features"):
        op.drop_index("uq_qa_features_root_name", table_name="qa_features")
    if "ix_qa_features_parent" in _indexes("qa_features"):
        op.drop_index("ix_qa_features_parent", table_name="qa_features")
    if "fk_qa_features_parent" in _fks("qa_features"):
        op.drop_constraint("fk_qa_features_parent", "qa_features", type_="foreignkey")
    if "fk_qa_features_updated_by" in _fks("qa_features"):
        op.drop_constraint("fk_qa_features_updated_by", "qa_features", type_="foreignkey")
    for name in ("parent_id", "requirement_ids", "updated_by"):
        if name in _cols("qa_features"):
            op.drop_column("qa_features", name)
    bind = op.get_bind()
    dups = bind.execute(
        sa.text(
            "SELECT count(*) FROM (SELECT system_id, name FROM qa_features "
            "GROUP BY system_id, name HAVING count(*) > 1) d"
        )
    ).scalar()
    if not dups:
        op.create_unique_constraint(
            "uq_qa_features_system_name", "qa_features", ["system_id", "name"]
        )
