"""调试试跑：缓存开关。

Revision ID: qa0007debugcache
Revises: qa0006debugrun

试跑默认命中跨 run 共享的 AI 缓存；关掉时本次执行不读也不写缓存。
"""

import sqlalchemy as sa
from alembic import op

revision = "qa0007debugcache"
down_revision = "qa0006debugrun"
branch_labels = None
depends_on = None


def _columns() -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("qa_runs")}


def upgrade() -> None:
    # 全新库在 qa0001 就建到了 head 形态，这里必须可跳过。
    if "debug_cache" in _columns():
        return
    op.add_column(
        "qa_runs",
        sa.Column(
            "debug_cache",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
    )


def downgrade() -> None:
    if "debug_cache" in _columns():
        op.drop_column("qa_runs", "debug_cache")