"""Secure channel rollout: when each device last used each channel mode.

Mirrors the runtime migration in ``central_server/db/database.py`` (guarded by
``PRAGMA user_version < 25``). Alembic is the out-of-band migration path for
environments that prefer it; the runtime block remains authoritative for
default deployments.

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-01
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0023"
down_revision: Union[str, None] = "0022"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("mobile_devices") as batch_op:
        batch_op.add_column(sa.Column("last_secure_at", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("last_plaintext_at", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("mobile_devices") as batch_op:
        batch_op.drop_column("last_plaintext_at")
        batch_op.drop_column("last_secure_at")
