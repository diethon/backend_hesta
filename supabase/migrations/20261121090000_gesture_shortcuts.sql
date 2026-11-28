-- ==============================================================================
-- HESTA SMART HOME - MIGRATION: GESTURE AI SHORTCUTS
-- ==============================================================================
-- The default gestures are now fixed (left hand 1-5 fingers selects the device,
-- right hand controls it) and no longer customizable per context. A home only
-- stores its user shortcuts, in the row with context = 'SHORTCUTS':
--   {"LEFT:FIST": {"action": "SELECT_DEVICE", "target": "<device uuid>"},
--    "BOTH:HAND_HEART": {"action": "RUN_SCENE", "target": "<scene uuid>"},
--    "COMBO:FIST+PINKY_UP": {"action": "GROUP_OFF", "target": "<group uuid>"}}
-- Rows of the previous per-context customization (GLOBAL / device types) are removed.

DELETE FROM home_gesture_bindings WHERE context <> 'SHORTCUTS';

COMMENT ON TABLE home_gesture_bindings IS
    'Gesture AI: per-home user shortcuts (context = SHORTCUTS). Default gestures live in GestureCatalog.';
