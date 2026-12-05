package com.hesta.backend.dto.response;

import java.time.OffsetDateTime;
import java.util.List;
import java.util.UUID;

/**
 * Gesture AI settings of a home (read by the SYNA app and the perception service).
 * idleTimeoutSeconds: 0 = gesture control never turns itself off. canEdit: only the home owner can change them.
 * speakerAnnouncements: the gesture camera reads its results aloud on the home speaker (gestures only, not voice).
 * requireActivation: gesture control starts only after both hands show SHAKA; false = always on (no idle timeout).
 */
public record GestureSettingsResponse(
        UUID homeId,
        boolean canEdit,
        int idleTimeoutSeconds,
        List<UUID> disabledDeviceIds,
        boolean speakerAnnouncements,
        boolean requireActivation,
        OffsetDateTime updatedAt) {
}
