package com.hesta.backend.dto.request;

import jakarta.validation.constraints.Max;
import jakarta.validation.constraints.Min;
import jakarta.validation.constraints.Size;

import java.util.List;
import java.util.UUID;

/**
 * Gesture AI settings of a home. A null field keeps its current value.
 *
 * @param idleTimeoutSeconds after this many seconds without any recognized gesture, gesture control goes back
 *                           to "not activated" (both hands SHAKA to start again); 0 = never
 * @param disabledDeviceIds  devices that must not be controlled by gestures (only for gesture types that have
 *                           at least 2 devices; at least one device of each type stays enabled)
 */
public record GestureSettingsUpdateRequest(
        @Min(value = 0, message = "INVALID_REQUEST")
        @Max(value = 3600, message = "INVALID_REQUEST")
        Integer idleTimeoutSeconds,
        @Size(max = 500, message = "INVALID_REQUEST")
        List<UUID> disabledDeviceIds) {
}
