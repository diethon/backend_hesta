package com.hesta.backend.dto.request;

import jakarta.validation.constraints.Size;

import java.util.UUID;

/**
 * Sent by the perception service when a face is recognized (profileId set) or a stranger is seen
 * (profileId null). unlock = false only records the sighting without opening the door.
 */
public record FaceRecognitionReportRequest(
        UUID profileId,
        Double confidence,
        Boolean unlock,
        @Size(max = 100, message = "INVALID_REQUEST") String cameraId) {
}
