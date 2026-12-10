"""validation des semaines par le manager

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-10
"""
from alembic import op
import sqlalchemy as sa


revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'validations_semaines',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('utilisateur_id', sa.Integer(), nullable=False),
        sa.Column('lundi', sa.Date(), nullable=False),
        sa.Column('valide_par_id', sa.Integer(), nullable=True),
        sa.Column('valide_le', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['utilisateur_id'], ['utilisateurs.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['valide_par_id'], ['utilisateurs.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('utilisateur_id', 'lundi', name='uq_validation_semaine'),
    )
    op.create_index('ix_validations_semaines_utilisateur_id', 'validations_semaines', ['utilisateur_id'])


def downgrade() -> None:
    op.drop_index('ix_validations_semaines_utilisateur_id', table_name='validations_semaines')
    op.drop_table('validations_semaines')
