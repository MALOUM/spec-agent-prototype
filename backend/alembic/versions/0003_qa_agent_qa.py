"""agent QA : campagnes et opérations

Deux tables : une campagne par spécification chargée (documents, décomptes, envois vers Xray) et
les travaux que l'agent y mène ensuite (affinage des exigences, génération des cas de test).

Revision ID: 0003_qa
Revises: 0003_po
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003_qa"
down_revision = "0003_po"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "qa_campaigns",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("language", sa.String(length=40), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("workflow_run_id", sa.String(length=64), nullable=False),
        sa.Column("error", sa.Text(), nullable=False),
        sa.Column("created_by", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("documents", sa.JSON(), nullable=False),
        sa.Column("summary", sa.JSON(), nullable=True),
        sa.Column("pushes", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_qa_campaigns_created_at", "qa_campaigns", ["created_at"], unique=False)
    op.create_index("ix_qa_campaigns_status", "qa_campaigns", ["status"], unique=False)
    op.create_table(
        "qa_operations",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("campaign_id", sa.String(length=32), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("requirement_ids", sa.JSON(), nullable=False),
        sa.Column("instructions", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("workflow_run_id", sa.String(length=64), nullable=False),
        sa.Column("error", sa.Text(), nullable=False),
        sa.Column("created_by", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["campaign_id"], ["qa_campaigns.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_qa_operations_campaign_id"), "qa_operations", ["campaign_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_qa_operations_campaign_id"), table_name="qa_operations")
    op.drop_table("qa_operations")
    op.drop_index("ix_qa_campaigns_status", table_name="qa_campaigns")
    op.drop_index("ix_qa_campaigns_created_at", table_name="qa_campaigns")
    op.drop_table("qa_campaigns")
