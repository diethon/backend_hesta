package com.hesta.backend.dto.response;

import com.hesta.backend.enums.FingerprintStatus;

import java.time.OffsetDateTime;
import java.util.UUID;

/**
 * One fingerprint. While ENROLLING, progressStep tells the app what the user must do:
 * SENDING, PLACE_FINGER_1, REMOVE_FINGER, PLACE_FINGER_2, RETRY_REMOVE_FINGER; DONE once ACTIVE.
 */
public record FingerprintResponse(
        UUID id,
        UUID doorDeviceId,
        String doorName,
        Integer fingerprintId,
        UUID userId,
        String memberName,
        String label,
        FingerprintStatus status,
        String progressStep,
        String message,
        OffsetDateTime lastUsedAt,
        OffsetDateTime createdAt,
        OffsetDateTime updatedAt) {
}
