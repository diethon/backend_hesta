package com.hesta.backend.dto.response;

import java.util.UUID;

/**
 * Outcome of a face recognition report. unlocked = the door command was acknowledged by the node.
 * result: UNLOCKED, RECOGNIZED (no unlock wanted / allowed), COOLDOWN, UNLOCK_FAILED, UNKNOWN_PERSON.
 */
public record FaceRecognitionResultResponse(
        String result,
        boolean unlocked,
        UUID profileId,
        String displayName,
        UUID doorDeviceId,
        String message) {
}
