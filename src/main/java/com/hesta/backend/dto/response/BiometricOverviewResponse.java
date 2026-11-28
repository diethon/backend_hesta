package com.hesta.backend.dto.response;

import java.util.List;
import java.util.UUID;

/** Everything the "Vân tay & khuôn mặt" settings screen needs in one call. canEdit = caller is a home owner. */
public record BiometricOverviewResponse(
        UUID homeId,
        boolean canEdit,
        List<BiometricDoorResponse> doors,
        List<BiometricMemberResponse> members,
        List<FingerprintResponse> fingerprints,
        List<FaceProfileResponse> faceProfiles) {
}
