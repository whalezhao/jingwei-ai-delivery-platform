"""调试试跑：run 上直接挂用例 YAML，并用标记与正式执行隔离。

Revision ID: qa0006debugrun
Revises: qa0005deploytrigger

试跑不落 TestCase：内容存在 debug_yaml 上，结果只用于调试，不进入统计。
"""

import sqlalchemy as sa
from alembic import op

revision = "qa0006debugrun"
down_revision = "qa0005deploytrigger"
branch_labels = None
depends_on = None


def _columns() -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("qa_runs")}


def upgrade() -> None:
    # 全新库在 qa0001 就建到了 head 形态，这里必须可跳过。
    if "is_debug" in _columns():
        return
    op.add_column(
        "qa_runs",
        sa.Column("is_debug", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column("qa_runs", sa.Column("debug_yaml", sa.Text(), nullable=True))
    op.add_column("qa_runs", sa.Column("debug_step_limit", sa.Integer(), nullable=True))


def downgrade() -> None:
    cols = _columns()
    for name in ("debug_step_limit", "debug_yaml", "is_debug"):
        if name in cols:
            op.drop_column("qa_runs", name)