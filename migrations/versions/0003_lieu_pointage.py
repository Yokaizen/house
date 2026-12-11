"""type de lieu (site ou domicile) d'un badgeage dans la zone

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-07
"""
from alembic import op
import sqlalchemy as sa


revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('pointages', schema=None) as batch_op:
        batch_op.add_column(sa.Column('lieu', sa.String(length=10), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('pointages', schema=None) as batch_op:
        batch_op.drop_column('lieu')
