package com.hesta.backend.dto.response;

import com.hesta.backend.enums.FaceProfileStatus;

import java.time.OffsetDateTime;
import java.util.UUID;

/** A person registered for Face AI and the training state of the home model for that person. */
public record FaceProfileResponse(
        UUID id,
        UUID userId,
        String memberName,
        String displayName,
        FaceProfileStatus status,
        boolean unlockEnabled,
        UUID doorDeviceId,
        String doorName,
        boolean hasSample,
        Long sampleSizeBytes,
        Integer sampleVersion,
        Integer trainedVersion,
        Integer samplesUsed,
        Double qualityScore,
        String trainingMessage,
        OffsetDateTime trainedAt,
        OffsetDateTime lastSeenAt,
        OffsetDateTime createdAt,
        OffsetDateTime updatedAt) {
}
