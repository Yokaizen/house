"""employés à 36 h 45 (au lieu de 35 h)

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-10
"""
from alembic import op


revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Décision du 2026-12-10 : les employés à 35 h passent à 36 h 45, comme les agents de maîtrise
    # et les cadres à l'horaire. Les autres contrats (temps partiels…) ne changent pas.
    op.execute("UPDATE utilisateurs SET heures_hebdo = 36.75 WHERE statut = 'employe' AND heures_hebdo = 35")


def downgrade() -> None:
    # Impossible de distinguer après coup les anciens 35 h des 36 h 45 : rien n'est défait.
    pass
