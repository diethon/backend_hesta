package com.hesta.backend.dto.request;

import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.Size;

import java.util.UUID;

/** Rename a fingerprint or change the member it belongs to (userId null = nobody). */
public record FingerprintUpdateRequest(
        @NotBlank(message = "BIOMETRIC_NAME_REQUIRED") @Size(max = 100, message = "INVALID_REQUEST") String label,
        UUID userId) {
}
