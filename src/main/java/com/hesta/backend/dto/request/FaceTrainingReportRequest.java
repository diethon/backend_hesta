package com.hesta.backend.dto.request;

import com.hesta.backend.enums.FaceProfileStatus;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Size;

/**
 * Sent by the perception service while / after training a face profile.
 * sampleVersion is the version of the video that was trained; a report for an older video is ignored.
 */
public record FaceTrainingReportRequest(
        @NotNull(message = "INVALID_REQUEST") Integer sampleVersion,
        @NotNull(message = "INVALID_REQUEST") FaceProfileStatus status,
        Integer samplesUsed,
        Double qualityScore,
        @Size(max = 500, message = "INVALID_REQUEST") String message) {
}
