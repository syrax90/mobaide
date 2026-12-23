"""Dev-server previews: add the preview_usage table.

Mirrors the runtime migration in ``central_server/db/database.py`` (guarded by
``PRAGMA user_version < 31``). Alembic is the out-of-band migration path for
environments that prefer it; the runtime block remains authoritative for
default deployments.

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-15
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0029"
down_revision: Union[str, None] = "0028"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "preview_usage",
        sa.Column("user_id", sa.Text(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("day", sa.Text(), nullable=False),
        sa.Column("bytes", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.PrimaryKeyConstraint("user_id", "day"),
    )
    op.create_index("idx_preview_usage_day", "preview_usage", ["day"])


def downgrade() -> None:
    op.drop_index("idx_preview_usage_day", table_name="preview_usage")
    op.drop_table("preview_usage")
