package com.hesta.backend.dto.response;

import java.util.UUID;

/** Active home member a fingerprint / face profile can belong to. */
public record BiometricMemberResponse(UUID userId, String fullName, String email) {
}
