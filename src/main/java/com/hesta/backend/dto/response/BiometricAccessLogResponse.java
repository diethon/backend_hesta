package com.hesta.backend.dto.response;

import com.hesta.backend.enums.BiometricMethod;

import java.time.OffsetDateTime;
import java.util.UUID;

public record BiometricAccessLogResponse(
        UUID id,
        BiometricMethod method,
        String result,
        UUID deviceId,
        Integer fingerprintId,
        UUID faceProfileId,
        UUID userId,
        String personLabel,
        Double confidence,
        String detail,
        OffsetDateTime createdAt) {
}
