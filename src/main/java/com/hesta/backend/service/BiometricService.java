package com.hesta.backend.service;

import com.hesta.backend.dto.response.BiometricAccessLogResponse;
import com.hesta.backend.dto.response.BiometricOverviewResponse;

import java.util.List;
import java.util.UUID;

/** Overview of the home's biometric access (doors, members, fingerprints, face profiles) and its access log. */
public interface BiometricService {
    BiometricOverviewResponse getOverview(UUID userId, UUID homeId);

    List<BiometricAccessLogResponse> getAccessLogs(UUID userId, UUID homeId, int limit);
}
