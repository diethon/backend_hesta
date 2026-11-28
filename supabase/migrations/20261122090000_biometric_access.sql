-- ==============================================================================
-- HESTA SMART HOME - MIGRATION: BIOMETRIC ACCESS (FINGERPRINT + FACE AI)
-- ==============================================================================
-- 1. home_fingerprints: fingerprints stored inside the AS608 sensor of a door node.
--    The template itself never leaves the sensor; the backend only keeps the slot
--    (fingerprint_id 1..capacity-1) and who it belongs to. Enrollment is started from
--    the SYNA app, the ESP32 reports progress on .../devices/{doorId}/event.
-- 2. home_face_profiles: people registered for Face AI. The app uploads a short
--    video of the person turning their head; the perception service downloads it,
--    extracts face embeddings, trains the home model and reports the result back.
-- 3. biometric_access_logs: every unlock / rejection by fingerprint or face, used for
--    auditing and later for per-person automation (habits, preferences).

CREATE TABLE IF NOT EXISTS home_fingerprints (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    home_id        UUID NOT NULL REFERENCES homes(id) ON DELETE CASCADE,
    device_id      UUID NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    fingerprint_id INTEGER NOT NULL,
    user_id        UUID REFERENCES users(id) ON DELETE SET NULL,
    label          VARCHAR(100) NOT NULL,
    status         VARCHAR(20) NOT NULL DEFAULT 'ENROLLING',
    progress_step  VARCHAR(40),
    message        VARCHAR(255),
    created_by     UUID REFERENCES users(id) ON DELETE SET NULL,
    last_used_at   TIMESTAMPTZ,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT chk_home_fingerprints_status
        CHECK (status IN ('ENROLLING', 'ACTIVE', 'FAILED', 'CANCELLED')),
    CONSTRAINT chk_home_fingerprints_slot CHECK (fingerprint_id > 0)
);

-- One live (enrolling or active) fingerprint per sensor slot.
CREATE UNIQUE INDEX IF NOT EXISTS uq_home_fingerprints_live_slot
    ON home_fingerprints (device_id, fingerprint_id)
    WHERE status IN ('ENROLLING', 'ACTIVE');
CREATE INDEX IF NOT EXISTS idx_home_fingerprints_home ON home_fingerprints (home_id);

CREATE TABLE IF NOT EXISTS home_face_profiles (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    home_id             UUID NOT NULL REFERENCES homes(id) ON DELETE CASCADE,
    user_id             UUID REFERENCES users(id) ON DELETE SET NULL,
    display_name        VARCHAR(100) NOT NULL,
    status              VARCHAR(20) NOT NULL DEFAULT 'PENDING_TRAINING',
    unlock_enabled      BOOLEAN NOT NULL DEFAULT TRUE,
    door_device_id      UUID REFERENCES devices(id) ON DELETE SET NULL,
    sample_path         VARCHAR(500),
    sample_content_type VARCHAR(100),
    sample_size_bytes   BIGINT,
    sample_version      INTEGER NOT NULL DEFAULT 1,
    trained_version     INTEGER NOT NULL DEFAULT 0,
    samples_used        INTEGER,
    quality_score       DOUBLE PRECISION,
    training_message    VARCHAR(500),
    trained_at          TIMESTAMPTZ,
    last_seen_at        TIMESTAMPTZ,
    created_by          UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT chk_home_face_profiles_status
        CHECK (status IN ('PENDING_TRAINING', 'TRAINING', 'TRAINED', 'FAILED'))
);

CREATE INDEX IF NOT EXISTS idx_home_face_profiles_home ON home_face_profiles (home_id);

CREATE TABLE IF NOT EXISTS biometric_access_logs (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    home_id         UUID NOT NULL REFERENCES homes(id) ON DELETE CASCADE,
    device_id       UUID REFERENCES devices(id) ON DELETE SET NULL,
    method          VARCHAR(20) NOT NULL,
    result          VARCHAR(30) NOT NULL,
    fingerprint_id  INTEGER,
    face_profile_id UUID REFERENCES home_face_profiles(id) ON DELETE SET NULL,
    user_id         UUID REFERENCES users(id) ON DELETE SET NULL,
    person_label    VARCHAR(100),
    confidence      DOUBLE PRECISION,
    detail          VARCHAR(255),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT chk_biometric_access_logs_method CHECK (method IN ('FINGERPRINT', 'FACE'))
);

CREATE INDEX IF NOT EXISTS idx_biometric_access_logs_home_time
    ON biometric_access_logs (home_id, created_at DESC);

COMMENT ON TABLE home_fingerprints IS 'Fingerprint slots of door sensors (AS608) and who they belong to.';
COMMENT ON TABLE home_face_profiles IS 'People registered for Face AI unlock; face video is stored on the backend disk.';
COMMENT ON TABLE biometric_access_logs IS 'Unlock attempts by fingerprint / face (audit + per-person automation).';
