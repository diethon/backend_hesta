package com.hesta.backend.dto.response;

import java.util.List;

/**
 * Gesture AI catalog for the SYNA app.
 *
 * @param gestures           every recognizable gesture (hands: RIGHT/LEFT for one-hand static gestures,
 *                           RIGHT for one-hand dynamic gestures, BOTH for two-hand gestures)
 * @param deviceTypes        device types in left-hand finger order
 * @param defaults           the fixed default gestures (read-only)
 * @param defaultGestureKeys "HAND:GESTURE" keys used by the defaults: not usable in shortcuts
 * @param shortcutActions    actions a shortcut can perform
 */
public record GestureCatalogResponse(
        List<GestureDefinition> gestures,
        List<DeviceTypeDefinition> deviceTypes,
        List<DefaultGesture> defaults,
        List<String> defaultGestureKeys,
        List<ShortcutActionDefinition> shortcutActions) {

    public record GestureDefinition(String code, String nameVi, String descriptionVi, String category,
                                    List<String> sources, boolean reserved, String reservedReason,
                                    List<String> hands) {
    }

    /** selectGesture: left-hand gesture that selects this type (POINTING = 1 ngón ... OPEN_PALM = 5 ngón). */
    public record DeviceTypeDefinition(String code, String nameVi, String selectGesture) {
    }

    /** context: GLOBAL or a device type (the right-hand gesture only applies while that type is selected). */
    public record DefaultGesture(String context, String hand, String gesture, String action, String actionNameVi,
                                 String target) {
    }

    /** targetKind: DEVICE | SCENE | GROUP. */
    public record ShortcutActionDefinition(String code, String nameVi, String targetKind) {
    }
}
