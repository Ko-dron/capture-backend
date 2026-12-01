"""Face embeddings for Find my photos (pgvector).

If the database has no pgvector extension available, the table is skipped and
face search simply stays unavailable; run this migration again later
(`alembic downgrade c2b3d4e5f6a7 && alembic upgrade head`) once it is.

Revision ID: d3c4e5f6a7b8
Revises: c2b3d4e5f6a7
Create Date: 2026-12-01
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d3c4e5f6a7b8"
down_revision: Union[str, Sequence[str], None] = "c2b3d4e5f6a7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _pgvector_available(bind) -> bool:
    return bool(
        bind.execute(sa.text("SELECT 1 FROM pg_available_extensions WHERE name = 'vector'")).scalar()
    )


def upgrade() -> None:
    bind = op.get_bind()
    if not _pgvector_available(bind):
        print("pgvector is not available on this database: skipping face_embeddings")
        return
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute(
        """
        CREATE TABLE face_embeddings (
            id uuid PRIMARY KEY,
            event_id uuid NOT NULL REFERENCES events(id) ON DELETE CASCADE,
            media_id uuid NOT NULL REFERENCES media(id) ON DELETE CASCADE,
            embedding vector(512) NOT NULL,
            bbox json,
            det_score double precision,
            created_at timestamptz DEFAULT now()
        )
        """
    )
    op.create_index("ix_face_embeddings_event_id", "face_embeddings", ["event_id"])
    op.create_index("ix_face_embeddings_media_id", "face_embeddings", ["media_id"])


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS face_embeddings")
