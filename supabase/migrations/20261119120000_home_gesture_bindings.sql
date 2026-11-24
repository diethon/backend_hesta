-- ==============================================================================
-- HESTA SMART HOME - MIGRATION: GESTURE AI CUSTOM BINDINGS PER HOME
-- ==============================================================================
-- One row per (home, context). A row exists only when the home owner customized
-- that context; otherwise the default binding table (GestureCatalog) applies.
-- context: GLOBAL | LIGHT | AC | FAN | GATE | ROLLING_DOOR | WATER_PUMP
-- bindings: JSON object {"GESTURE_CODE": "ACTION_CODE", ...}

CREATE TABLE IF NOT EXISTS home_gesture_bindings (
    id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    home_id    UUID NOT NULL REFERENCES homes(id) ON DELETE CASCADE,
    context    VARCHAR(30) NOT NULL,
    bindings   JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_by UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_home_gesture_bindings_home_context UNIQUE (home_id, context),
    CONSTRAINT chk_home_gesture_bindings_object CHECK (jsonb_typeof(bindings) = 'object')
);
