package com.hesta.backend.service.impl;

import com.hesta.backend.dto.response.BiometricAccessLogResponse;
import com.hesta.backend.dto.response.BiometricOverviewResponse;
import com.hesta.backend.repository.BiometricAccessLogRepository;
import com.hesta.backend.service.BiometricService;
import com.hesta.backend.service.FaceProfileService;
import com.hesta.backend.service.FingerprintService;
import com.hesta.backend.service.HomeAuthorizationService;
import lombok.RequiredArgsConstructor;
import org.springframework.data.domain.PageRequest;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.util.List;
import java.util.UUID;

@Service
@RequiredArgsConstructor
public class BiometricServiceImpl implements BiometricService {
    private final HomeAuthorizationService authorizationService;
    private final FingerprintService fingerprintService;
    private final FaceProfileService faceProfileService;
    private final BiometricAccessLogRepository accessLogRepository;
    private final BiometricHomeSupport support;

    @Override
    @Transactional
    public BiometricOverviewResponse getOverview(UUID userId, UUID homeId) {
        authorizationService.requireAccess(userId, homeId);
        boolean canEdit = authorizationService.loadAccessContext(homeId, userId).isOwner();
        return new BiometricOverviewResponse(
                homeId,
                canEdit,
                support.doorResponses(support.doors(homeId)),
                List.copyOf(support.members(homeId).values()),
                fingerprintService.list(userId, homeId),
                faceProfileService.list(userId, homeId));
    }

    @Override
    @Transactional(readOnly = true)
    public List<BiometricAccessLogResponse> getAccessLogs(UUID userId, UUID homeId, int limit) {
        authorizationService.requireAccess(userId, homeId);
        int size = Math.max(1, Math.min(limit, 200));
        return accessLogRepository.findByHomeIdOrderByCreatedAtDesc(homeId, PageRequest.of(0, size)).stream()
                .map(l -> new BiometricAccessLogResponse(l.getId(), l.getMethod(), l.getResult(), l.getDeviceId(),
                        l.getFingerprintId(), l.getFaceProfileId(), l.getUserId(), l.getPersonLabel(),
                        l.getConfidence(), l.getDetail(), l.getCreatedAt()))
                .toList();
    }
}
