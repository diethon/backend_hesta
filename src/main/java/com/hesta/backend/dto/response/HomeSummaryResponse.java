package com.hesta.backend.dto.response;

import com.hesta.backend.enums.AccessScope;
import com.hesta.backend.enums.HomeRole;

import java.util.UUID;

public record HomeSummaryResponse(
        UUID homeId,
        String homeName,
        HomeRole role,
        AccessScope accessScope,
        boolean hasCamera) {
}
