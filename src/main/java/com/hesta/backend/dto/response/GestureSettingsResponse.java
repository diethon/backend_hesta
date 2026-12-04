package com.hesta.backend.dto.response;

import java.time.OffsetDateTime;
import java.util.List;
import java.util.UUID;

/**
 * Gesture AI settings of a home (read by the SYNA app and the perception service).
 * idleTimeoutSeconds: 0 = gesture control never turns itself off. canEdit: only the home owner can change them.
 */
public record GestureSettingsResponse(
        UUID homeId,
        boolean canEdit,
        int idleTimeoutSeconds,
        List<UUID> disabledDeviceIds,
        OffsetDateTime updatedAt) {
}
