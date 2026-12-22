package com.hesta.backend.falldetection.controller;

import com.hesta.backend.exception.AppException;
import com.hesta.backend.exception.ErrorCode;
import com.hesta.backend.security.CustomUserDetails;
import com.hesta.backend.security.policy.AccessPolicyType;
import com.hesta.backend.security.policy.HomeAccessPolicy;
import com.hesta.backend.service.RealtimeSubscriptionService;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.annotation.AuthenticationPrincipal;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RestController;

import java.util.UUID;

@RestController
public class FallCameraAccessController {

    private final RealtimeSubscriptionService homeAccess;
    private final UUID cameraHomeId;

    public FallCameraAccessController(
            RealtimeSubscriptionService homeAccess,
            @Value("${HESTA_FALL_CAMERA_HOME_ID:}") UUID cameraHomeId) {
        this.homeAccess = homeAccess;
        this.cameraHomeId = cameraHomeId;
    }

    @GetMapping("/api/v1/fall-camera/authorize")
    @HomeAccessPolicy(AccessPolicyType.HOME_ACCESS)
    public ResponseEntity<Void> authorize(
            @AuthenticationPrincipal CustomUserDetails user,
            @RequestHeader(value = "X-Hesta-Camera-Home", required = false) UUID requestedHomeId) {
        if (user == null) {
            throw new AppException(ErrorCode.UNAUTHENTICATED);
        }
        if (cameraHomeId == null || !cameraHomeId.equals(requestedHomeId)) {
            throw new AppException(ErrorCode.UNAUTHORIZED);
        }
        homeAccess.authorizeSubscription(user.getId(), cameraHomeId);
        return ResponseEntity.noContent().build();
    }
}
