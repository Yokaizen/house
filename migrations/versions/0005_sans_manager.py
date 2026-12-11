"""choix « Pas de manager » (membres du CODIR)

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-10
"""
from alembic import op
import sqlalchemy as sa


revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Comptes existants : manager « non renseigné » ; les RH choisissent « Pas de manager » ensuite.
    with op.batch_alter_table('utilisateurs', schema=None) as batch_op:
        batch_op.add_column(sa.Column('sans_manager', sa.Boolean(), server_default=sa.false(), nullable=False))


def downgrade() -> None:
    with op.batch_alter_table('utilisateurs', schema=None) as batch_op:
        batch_op.drop_column('sans_manager')
