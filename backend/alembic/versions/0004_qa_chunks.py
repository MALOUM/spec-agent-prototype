"""agent QA : passages des documents dans pgvector

Les passages des documents d'une campagne (texte, chemin de titres, vecteur) quittent S3 pour
une table de la base : la recherche par le sens et par les mots s'y fait directement.

Le worker écrit et lit cette table (contrat : `specs/001-qa-docling-pgvector/contracts/qa_chunks.md`).
L'API n'en fait rien d'autre que la laisser se vider avec la campagne (suppression en cascade) ;
elle n'a donc pas de modèle SQLAlchemy, ce qui garde ses tests sur SQLite.

Revision ID: 0004_qa_chunks
Revises: 0003_qa
"""

from __future__ import annotations

from alembic import op

revision = "0004_qa_chunks"
down_revision = "0003_qa"
branch_labels = None
depends_on = None

# Colonnes utilisées par le worker (`spec_agent.qa_store.COLUMNS`) : un test compare les deux.
TABLE = """
CREATE TABLE qa_chunks (
    id BIGSERIAL PRIMARY KEY,
    campaign_id VARCHAR(32) NOT NULL REFERENCES qa_campaigns (id) ON DELETE CASCADE,
    doc_id VARCHAR(32) NOT NULL,
    role VARCHAR(16) NOT NULL,
    filename VARCHAR(200) NOT NULL,
    section_id VARCHAR(200) NOT NULL,
    section_title VARCHAR(200) NOT NULL,
    path TEXT NOT NULL,
    position INTEGER NOT NULL,
    text TEXT NOT NULL,
    context TEXT NOT NULL DEFAULT '',
    digest CHAR(40) NOT NULL,
    search_text TEXT NOT NULL,
    embedding vector,
    embedding_model VARCHAR(120) NOT NULL DEFAULT '',
    tsv tsvector GENERATED ALWAYS AS (to_tsvector('simple', search_text)) STORED,
    CONSTRAINT uq_qa_chunks_position UNIQUE (campaign_id, doc_id, position)
)
"""


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":  # pragma: no cover - la pile tourne sur PostgreSQL
        raise RuntimeError("La table qa_chunks demande PostgreSQL avec l'extension pgvector.")
    installed = bind.exec_driver_sql("SELECT 1 FROM pg_extension WHERE extname = 'vector'").first()
    if not installed:
        available = bind.exec_driver_sql(
            "SELECT 1 FROM pg_available_extensions WHERE name = 'vector'"
        ).first()
        if not available:
            raise RuntimeError(
                "L'extension pgvector n'est pas installée sur ce serveur PostgreSQL. "
                "Utilisez l'image pgvector/pgvector:pg15 (voir docker-compose.yml)."
            )
        # Demande un compte autorisé à créer des extensions. Dans la pile Docker, db-init l'a déjà fait.
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute(TABLE)
    op.execute("CREATE INDEX ix_qa_chunks_tsv ON qa_chunks USING GIN (tsv)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS qa_chunks")
