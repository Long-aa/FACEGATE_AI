-- ============================================================
-- FaceGate AI — Database Migration 009: 128D SFace pgvector & HNSW
-- Adds vector(128) column + HNSW cosine index alongside vector(512)
-- so both OpenCV SFace (128D) and ArcFace (512D) execute O(log N) ANN search.
-- ============================================================

CREATE EXTENSION IF NOT EXISTS vector;

ALTER TABLE face_profiles
ADD COLUMN IF NOT EXISTS embedding_128 vector(128);

CREATE INDEX IF NOT EXISTS idx_face_embedding_128_hnsw
ON face_profiles
USING hnsw (embedding_128 vector_cosine_ops)
WITH (m = 16, ef_construction = 64);
