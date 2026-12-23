"""agent PO : backlogs

Revision ID: 0003_po
Revises: 0002
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003_po"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "po_backlogs",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("title", sa.String(160), nullable=False),
        sa.Column("document_name", sa.String(200), nullable=False, server_default=""),
        sa.Column("document_chars", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("language", sa.String(40), nullable=False, server_default=""),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("workflow_run_id", sa.String(64), nullable=False, server_default=""),
        sa.Column("error", sa.Text(), nullable=False, server_default=""),
        sa.Column("epics", sa.JSON(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("refine", sa.JSON(), nullable=True),
        sa.Column("meta", sa.JSON(), nullable=False),
        sa.Column("jira_project_key", sa.String(20), nullable=False, server_default=""),
        sa.Column("created_by", sa.String(32), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_po_backlogs_created_at", "po_backlogs", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_po_backlogs_created_at", table_name="po_backlogs")
    op.drop_table("po_backlogs")
