"""Add 128D SFace pgvector column and HNSW cosine indexes for both 512D and 128D.

Revision ID: 0002_pgvector_dual_dim_hnsw
Revises: 0001_baseline_schema
Create Date: 2026-12-20
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import context, op
from sqlalchemy import inspect, text

revision: str = "0002_pgvector_dual_dim_hnsw"
down_revision: Union[str, None] = "0001_baseline_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name
    if context.is_offline_mode():
        if dialect == "postgresql":
            op.execute("CREATE EXTENSION IF NOT EXISTS vector;")
            op.execute("ALTER TABLE face_profiles ADD COLUMN IF NOT EXISTS embedding vector(512);")
            op.execute("ALTER TABLE face_profiles ADD COLUMN IF NOT EXISTS embedding_128 vector(128);")
            op.execute(
                "CREATE INDEX IF NOT EXISTS idx_face_embedding_hnsw "
                "ON face_profiles USING hnsw (embedding vector_cosine_ops) "
                "WITH (m = 16, ef_construction = 64);"
            )
            op.execute(
                "CREATE INDEX IF NOT EXISTS idx_face_embedding_128_hnsw "
                "ON face_profiles USING hnsw (embedding_128 vector_cosine_ops) "
                "WITH (m = 16, ef_construction = 64);"
            )
        else:
            op.execute("ALTER TABLE face_profiles ADD COLUMN embedding_128 TEXT;")
        return

    inspector = inspect(bind)
    if "face_profiles" not in inspector.get_table_names():
        return
    cols = {c["name"] for c in inspector.get_columns("face_profiles")}

    if dialect == "postgresql":
        has_avail = bind.execute(
            text("SELECT 1 FROM pg_available_extensions WHERE name = 'vector'")
        ).scalar()
        if has_avail:
            bind.execute(text("CREATE EXTENSION IF NOT EXISTS vector;"))
            if "embedding" not in cols:
                bind.execute(text("ALTER TABLE face_profiles ADD COLUMN IF NOT EXISTS embedding vector(512);"))
            if "embedding_128" not in cols:
                bind.execute(text("ALTER TABLE face_profiles ADD COLUMN IF NOT EXISTS embedding_128 vector(128);"))
            bind.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS idx_face_embedding_hnsw "
                    "ON face_profiles USING hnsw (embedding vector_cosine_ops) "
                    "WITH (m = 16, ef_construction = 64);"
                )
            )
            bind.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS idx_face_embedding_128_hnsw "
                    "ON face_profiles USING hnsw (embedding_128 vector_cosine_ops) "
                    "WITH (m = 16, ef_construction = 64);"
                )
            )
        elif "embedding_128" not in cols:
            bind.execute(text("ALTER TABLE face_profiles ADD COLUMN IF NOT EXISTS embedding_128 DOUBLE PRECISION[];"))
    else:
        if "embedding_128" not in cols:
            bind.execute(text("ALTER TABLE face_profiles ADD COLUMN embedding_128 TEXT;"))


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(text("DROP INDEX IF EXISTS idx_face_embedding_128_hnsw;"))
        bind.execute(text("ALTER TABLE face_profiles DROP COLUMN IF EXISTS embedding_128;"))
