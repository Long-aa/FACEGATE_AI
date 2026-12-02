-- ============================================================
-- FaceGate AI — Automated Database Bootstrap
-- Initializes pgvector, applies migrations 001-007, and seeds initial data.
-- ============================================================

-- 1. Extensions
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS "pgcrypto";

-- 2. Migrations
\i /docker-entrypoint-initdb.d/database/migrations/001_init_schema.sql
\i /docker-entrypoint-initdb.d/database/migrations/002_access_logs_matrix.sql
\i /docker-entrypoint-initdb.d/database/migrations/003_pgvector_upgrade.sql
\i /docker-entrypoint-initdb.d/database/migrations/004_avatar_url_text.sql
\i /docker-entrypoint-initdb.d/database/migrations/005_departments_and_indexes.sql
\i /docker-entrypoint-initdb.d/database/migrations/006_alert_incident_sla_upgrade.sql
\i /docker-entrypoint-initdb.d/database/migrations/007_enterprise_sites_zones_governance.sql

-- 3. Base Seeds (Admin user, Default roles, Doors, Cameras)
\i /docker-entrypoint-initdb.d/database/seeds/001_initial_seeds.sql
