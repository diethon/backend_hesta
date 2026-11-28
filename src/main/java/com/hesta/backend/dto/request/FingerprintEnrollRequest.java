package com.hesta.backend.dto.request;

import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Size;

import java.util.UUID;

/** Start enrolling a new fingerprint on the sensor of a door. userId links the finger to a home member (optional). */
public record FingerprintEnrollRequest(
        @NotNull(message = "BIOMETRIC_DOOR_INVALID") UUID doorDeviceId,
        @NotBlank(message = "BIOMETRIC_NAME_REQUIRED") @Size(max = 100, message = "INVALID_REQUEST") String label,
        UUID userId) {
}
