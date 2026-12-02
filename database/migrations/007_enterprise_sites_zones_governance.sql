-- ============================================================
-- Migration 007: Phase 4 Enterprise Multi-Site, Security Zones
--                & Privacy/Governance Extensions
-- ============================================================

-- 1. Sites table (Buildings / Branches / Campuses)
CREATE TABLE IF NOT EXISTS sites (
    id VARCHAR(36) PRIMARY KEY DEFAULT gen_random_uuid()::text,
    code VARCHAR(50) UNIQUE NOT NULL,
    name VARCHAR(150) NOT NULL,
    address VARCHAR(255),
    timezone VARCHAR(64) NOT NULL DEFAULT 'Asia/Ho_Chi_Minh',
    status VARCHAR(30) NOT NULL DEFAULT 'ACTIVE',
    is_deleted BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_sites_code ON sites(code);
CREATE INDEX IF NOT EXISTS idx_sites_is_deleted ON sites(is_deleted);

-- 2. Security Zones table (Floors / Server Rooms / Vaults)
CREATE TABLE IF NOT EXISTS zones (
    id VARCHAR(36) PRIMARY KEY DEFAULT gen_random_uuid()::text,
    site_id VARCHAR(36) NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
    code VARCHAR(50) UNIQUE NOT NULL,
    name VARCHAR(150) NOT NULL,
    security_level VARCHAR(30) NOT NULL DEFAULT 'STANDARD',
    floor_label VARCHAR(50),
    description TEXT,
    is_deleted BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_zones_site_id ON zones(site_id);
CREATE INDEX IF NOT EXISTS idx_zones_code ON zones(code);
CREATE INDEX IF NOT EXISTS idx_zones_security_level ON zones(security_level);

-- 3. Link Doors to Security Zones (nullable for backward compatibility)
ALTER TABLE doors ADD COLUMN IF NOT EXISTS zone_id VARCHAR(36) REFERENCES zones(id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS idx_doors_zone_id ON doors(zone_id);
