package com.hesta.backend.dto.request;

import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.Size;

import java.util.UUID;

/**
 * Full update of the editable fields of a face profile.
 * doorDeviceId null = recognizing this person opens no door.
 */
public record FaceProfileUpdateRequest(
        @NotBlank(message = "BIOMETRIC_NAME_REQUIRED") @Size(max = 100, message = "INVALID_REQUEST") String displayName,
        UUID userId,
        boolean unlockEnabled,
        UUID doorDeviceId) {
}
