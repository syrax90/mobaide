"""Uninstall order of an enrolled phone, and who may collect agent_uninstall.

Mirrors the runtime migration in ``central_server/db/database.py`` (guarded by
``PRAGMA user_version < 31``). Alembic is the out-of-band migration path for
environments that prefer it; the runtime block remains authoritative for
default deployments.

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-23
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0029"
down_revision: Union[str, None] = "0028"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("agents") as batch_op:
        batch_op.add_column(
            sa.Column(
                "supports_uninstall_order",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("0"),
            )
        )
    with op.batch_alter_table("agent_uninstall_requests") as batch_op:
        batch_op.add_column(
            sa.Column(
                "min_protocol_version",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("0"),
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("agent_uninstall_requests") as batch_op:
        batch_op.drop_column("min_protocol_version")
    with op.batch_alter_table("agents") as batch_op:
        batch_op.drop_column("supports_uninstall_order")
