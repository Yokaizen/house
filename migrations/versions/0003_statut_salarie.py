"""statut du salarié (employé, agent de maîtrise, cadre, cadre au forfait jours)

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
    # Comptes existants : Employé, contrat inchangé ; les RH ajustent ensuite.
    with op.batch_alter_table('utilisateurs', schema=None) as batch_op:
        batch_op.add_column(sa.Column('statut', sa.String(length=20), server_default='employe', nullable=False))
        batch_op.add_column(sa.Column('jours_forfait', sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('utilisateurs', schema=None) as batch_op:
        batch_op.drop_column('jours_forfait')
        batch_op.drop_column('statut')
