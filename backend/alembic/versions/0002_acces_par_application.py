"""accès par application

Les comptes existants gardent l'accès au générateur de spécifications, seule application jusqu'ici.

Revision ID: 0002
Revises: 0001
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("apps", sa.JSON(), nullable=False, server_default="[]"))
    op.execute("""UPDATE users SET apps = '["specifications"]'""")


def downgrade() -> None:
    op.drop_column("users", "apps")
