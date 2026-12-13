"""Add last_step, raw_path and transcode_path columns to job table

Revision ID: f4a1c9d2b7e3
Revises: edf2272c0a9d
Create Date: 2026-11-14

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'f4a1c9d2b7e3'
down_revision = 'edf2272c0a9d'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('job', schema=None) as batch_op:
        batch_op.add_column(sa.Column('last_step', sa.String(length=20), nullable=True))
        batch_op.add_column(sa.Column('raw_path', sa.String(length=256), nullable=True))
        batch_op.add_column(sa.Column('transcode_path', sa.String(length=256), nullable=True))


def downgrade():
    with op.batch_alter_table('job', schema=None) as batch_op:
        batch_op.drop_column('transcode_path')
        batch_op.drop_column('raw_path')
        batch_op.drop_column('last_step')
