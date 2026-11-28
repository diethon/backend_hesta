package com.hesta.backend.dto.request;

import jakarta.validation.constraints.NotNull;

import java.util.UUID;

/** Ask the door node to report the fingerprint slots stored in its sensor. */
public record FingerprintSyncRequest(@NotNull(message = "BIOMETRIC_DOOR_INVALID") UUID doorDeviceId) {
}
