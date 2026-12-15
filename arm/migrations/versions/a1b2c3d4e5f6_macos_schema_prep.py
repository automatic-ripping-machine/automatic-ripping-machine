"""macOS schema prep: widen path/hardware columns and add job progress fields

Revision ID: a1b2c3d4e5f6
Revises: edf2272c0a9d
Create Date: 2026-12-13

"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "a1b2c3d4e5f6"
down_revision = "edf2272c0a9d"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Widen device/hardware string columns and add structured job progress columns."""
    with op.batch_alter_table("job", schema=None) as batch_op:
        batch_op.alter_column(
            "devpath",
            existing_type=sa.String(length=15),
            type_=sa.String(length=64),
            existing_nullable=True,
        )
        batch_op.alter_column(
            "mountpoint",
            existing_type=sa.String(length=20),
            type_=sa.String(length=255),
            existing_nullable=True,
        )
        batch_op.add_column(sa.Column("progress_percent", sa.Float(), nullable=True))
        batch_op.add_column(sa.Column("eta", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("current_track", sa.String(length=64), nullable=True))

    with op.batch_alter_table("system_drives", schema=None) as batch_op:
        batch_op.alter_column(
            "connection",
            existing_type=sa.String(length=5),
            type_=sa.String(length=32),
            existing_nullable=True,
        )


def downgrade() -> None:
    """Revert structured job progress columns and widened string columns."""
    with op.batch_alter_table("system_drives", schema=None) as batch_op:
        batch_op.alter_column(
            "connection",
            existing_type=sa.String(length=32),
            type_=sa.String(length=5),
            existing_nullable=True,
        )

    with op.batch_alter_table("job", schema=None) as batch_op:
        batch_op.drop_column("current_track")
        batch_op.drop_column("eta")
        batch_op.drop_column("progress_percent")
        batch_op.alter_column(
            "mountpoint",
            existing_type=sa.String(length=255),
            type_=sa.String(length=20),
            existing_nullable=True,
        )
        batch_op.alter_column(
            "devpath",
            existing_type=sa.String(length=64),
            type_=sa.String(length=15),
            existing_nullable=True,
        )
