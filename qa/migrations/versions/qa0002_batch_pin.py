"""执行记录冻结标记。

Revision ID: qa0002batchpin
Revises: qa0001baseline
"""

import sqlalchemy as sa
from alembic import op

revision = "qa0002batchpin"
down_revision = "qa0001baseline"
branch_labels = None
depends_on = None


def _columns() -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("qa_run_batches")}


def upgrade() -> None:
    # 全新库在 qa0001 就用当前 metadata 建到了 head 形态，这里必须可跳过。
    if "pinned" in _columns():
        return
    op.add_column(
        "qa_run_batches",
        sa.Column("pinned", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.alter_column("qa_run_batches", "pinned", server_default=None)


def downgrade() -> None:
    if "pinned" in _columns():
        op.drop_column("qa_run_batches", "pinned")
