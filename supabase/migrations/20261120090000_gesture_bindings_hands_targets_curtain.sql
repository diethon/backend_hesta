-- ==============================================================================
-- HESTA SMART HOME - MIGRATION: GESTURE BINDINGS PER HAND + TARGETS, GATE -> CURTAIN
-- ==============================================================================
-- New bindings format (home_gesture_bindings.bindings):
--   {"RIGHT:FIST": {"action": "POWER_OFF"},
--    "LEFT:ROCK":  {"action": "RUN_SCENE", "target": "<scene uuid>"}}
-- Old format {"FIST": "POWER_OFF"} meant the right hand and had no target.
-- The gesture system no longer controls a gate; the gate context became CURTAIN.

-- 1. Convert legacy entries (bare gesture key and/or plain string value)
UPDATE home_gesture_bindings b
SET bindings = converted.doc
FROM (
    SELECT id,
           COALESCE(
               jsonb_object_agg(
                   CASE WHEN e.key LIKE '%:%' THEN e.key ELSE 'RIGHT:' || e.key END,
                   CASE WHEN jsonb_typeof(e.value) = 'string'
                        THEN jsonb_build_object('action', e.value)
                        ELSE e.value END
               ) FILTER (WHERE e.key IS NOT NULL),
               '{}'::jsonb
           ) AS doc
    FROM home_gesture_bindings
    LEFT JOIN LATERAL jsonb_each(bindings) e ON TRUE
    GROUP BY id
) converted
WHERE b.id = converted.id
  AND b.bindings IS DISTINCT FROM converted.doc;

-- 2. GATE -> CURTAIN (only when the home has no CURTAIN row yet); ROLLING_DOOR is no longer a context
UPDATE home_gesture_bindings g
SET context = 'CURTAIN'
WHERE g.context = 'GATE'
  AND NOT EXISTS (
      SELECT 1 FROM home_gesture_bindings c WHERE c.home_id = g.home_id AND c.context = 'CURTAIN'
  );

DELETE FROM home_gesture_bindings WHERE context IN ('GATE', 'ROLLING_DOOR');
