package com.hesta.backend.dto.response;

import java.util.UUID;

/** A door of the home that fingerprints / face profiles can be attached to. */
public record BiometricDoorResponse(UUID id, String name, String deviceType, String roomName, String status) {
}
