package com.hesta.backend.dto.event;

import com.hesta.backend.enums.BiometricMethod;

import java.time.OffsetDateTime;
import java.util.UUID;

/**
 * Published (Spring ApplicationEvent) whenever a person is identified or rejected by fingerprint / Face AI.
 * Extension point for per-person automation: apply someone's preferred scene when they arrive,
 * learn habits, raise an alert for strangers (result UNKNOWN_PERSON / REJECTED / LOCKOUT)...
 */
public record BiometricAccessEvent(
        UUID homeId,
        BiometricMethod method,
        String result,
        UUID userId,
        UUID faceProfileId,
        Integer fingerprintId,
        String personLabel,
        UUID deviceId,
        Double confidence,
        OffsetDateTime occurredAt) {
}
