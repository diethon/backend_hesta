package com.hesta.backend.controller;

import com.hesta.backend.dto.request.FaceProfileUpdateRequest;
import com.hesta.backend.dto.request.FaceRecognitionReportRequest;
import com.hesta.backend.dto.request.FaceTrainingReportRequest;
import com.hesta.backend.dto.request.FingerprintEnrollRequest;
import com.hesta.backend.dto.request.FingerprintSyncRequest;
import com.hesta.backend.dto.request.FingerprintUpdateRequest;
import com.hesta.backend.dto.response.ApiResponse;
import com.hesta.backend.dto.response.BiometricAccessLogResponse;
import com.hesta.backend.dto.response.BiometricOverviewResponse;
import com.hesta.backend.dto.response.FaceProfileResponse;
import com.hesta.backend.dto.response.FaceRecognitionResultResponse;
import com.hesta.backend.dto.response.FingerprintResponse;
import com.hesta.backend.security.CustomUserDetails;
import com.hesta.backend.security.policy.AccessPolicyType;
import com.hesta.backend.security.policy.HomeAccessPolicy;
import com.hesta.backend.service.BiometricService;
import com.hesta.backend.service.FaceProfileService;
import com.hesta.backend.service.FingerprintService;
import jakarta.validation.Valid;
import lombok.RequiredArgsConstructor;
import org.springframework.core.io.Resource;
import org.springframework.http.HttpHeaders;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.annotation.AuthenticationPrincipal;
import org.springframework.web.bind.annotation.DeleteMapping;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.PutMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.multipart.MultipartFile;

import java.util.List;
import java.util.UUID;

/**
 * Biometric access of a home: fingerprints (AS608 sensor of a door node) and Face AI profiles.
 * Members read; the home OWNER enrolls / edits. The perception service (logged in as an owner)
 * downloads face videos, reports training results and recognitions.
 */
@RestController
@RequestMapping("/api/v1/homes/{homeId}")
@RequiredArgsConstructor
public class BiometricController {
    private final BiometricService biometricService;
    private final FingerprintService fingerprintService;
    private final FaceProfileService faceProfileService;

    // ------------------------------------------------------------------ overview

    @GetMapping("/biometrics")
    @HomeAccessPolicy(value = AccessPolicyType.HOME_ACCESS, description = "Settings screen: doors, members, fingerprints, faces")
    public ApiResponse<BiometricOverviewResponse> getOverview(
            @AuthenticationPrincipal CustomUserDetails user, @PathVariable UUID homeId) {
        return ok(biometricService.getOverview(user.getId(), homeId));
    }

    @GetMapping("/biometrics/access-logs")
    @HomeAccessPolicy(value = AccessPolicyType.HOME_ACCESS, description = "Fingerprint / face unlock history")
    public ApiResponse<List<BiometricAccessLogResponse>> getAccessLogs(
            @AuthenticationPrincipal CustomUserDetails user, @PathVariable UUID homeId,
            @RequestParam(defaultValue = "50") int limit) {
        return ok(biometricService.getAccessLogs(user.getId(), homeId, limit));
    }

    // ------------------------------------------------------------------ fingerprints

    @GetMapping("/fingerprints")
    @HomeAccessPolicy(value = AccessPolicyType.HOME_ACCESS, description = "List fingerprints")
    public ApiResponse<List<FingerprintResponse>> listFingerprints(
            @AuthenticationPrincipal CustomUserDetails user, @PathVariable UUID homeId) {
        return ok(fingerprintService.list(user.getId(), homeId));
    }

    @GetMapping("/fingerprints/{fingerprintId}")
    @HomeAccessPolicy(value = AccessPolicyType.HOME_ACCESS, description = "Enrollment progress polling")
    public ApiResponse<FingerprintResponse> getFingerprint(
            @AuthenticationPrincipal CustomUserDetails user, @PathVariable UUID homeId,
            @PathVariable UUID fingerprintId) {
        return ok(fingerprintService.get(user.getId(), homeId, fingerprintId));
    }

    @PostMapping("/fingerprints")
    @HomeAccessPolicy(AccessPolicyType.HOME_OWNER)
    public ApiResponse<FingerprintResponse> enrollFingerprint(
            @AuthenticationPrincipal CustomUserDetails user, @PathVariable UUID homeId,
            @Valid @RequestBody FingerprintEnrollRequest request) {
        return ok(fingerprintService.startEnrollment(user.getId(), homeId, request));
    }

    @PostMapping("/fingerprints/{fingerprintId}/cancel")
    @HomeAccessPolicy(AccessPolicyType.HOME_OWNER)
    public ApiResponse<FingerprintResponse> cancelFingerprint(
            @AuthenticationPrincipal CustomUserDetails user, @PathVariable UUID homeId,
            @PathVariable UUID fingerprintId) {
        return ok(fingerprintService.cancelEnrollment(user.getId(), homeId, fingerprintId));
    }

    @PutMapping("/fingerprints/{fingerprintId}")
    @HomeAccessPolicy(AccessPolicyType.HOME_OWNER)
    public ApiResponse<FingerprintResponse> updateFingerprint(
            @AuthenticationPrincipal CustomUserDetails user, @PathVariable UUID homeId,
            @PathVariable UUID fingerprintId, @Valid @RequestBody FingerprintUpdateRequest request) {
        return ok(fingerprintService.update(user.getId(), homeId, fingerprintId, request));
    }

    @DeleteMapping("/fingerprints/{fingerprintId}")
    @HomeAccessPolicy(AccessPolicyType.HOME_OWNER)
    public ApiResponse<Void> deleteFingerprint(
            @AuthenticationPrincipal CustomUserDetails user, @PathVariable UUID homeId,
            @PathVariable UUID fingerprintId) {
        fingerprintService.delete(user.getId(), homeId, fingerprintId);
        return ApiResponse.<Void>builder().message("Đã xóa vân tay").build();
    }

    @PostMapping("/fingerprints/sync")
    @HomeAccessPolicy(AccessPolicyType.HOME_OWNER)
    public ApiResponse<Void> syncFingerprints(
            @AuthenticationPrincipal CustomUserDetails user, @PathVariable UUID homeId,
            @Valid @RequestBody FingerprintSyncRequest request) {
        fingerprintService.sync(user.getId(), homeId, request);
        return ApiResponse.<Void>builder().message("Đã yêu cầu cửa gửi danh sách vân tay").build();
    }

    // ------------------------------------------------------------------ face profiles

    @GetMapping("/face-profiles")
    @HomeAccessPolicy(value = AccessPolicyType.HOME_ACCESS, description = "App screen, perception service sync")
    public ApiResponse<List<FaceProfileResponse>> listFaceProfiles(
            @AuthenticationPrincipal CustomUserDetails user, @PathVariable UUID homeId) {
        return ok(faceProfileService.list(user.getId(), homeId));
    }

    @PostMapping(value = "/face-profiles", consumes = MediaType.MULTIPART_FORM_DATA_VALUE)
    @HomeAccessPolicy(AccessPolicyType.HOME_OWNER)
    public ApiResponse<FaceProfileResponse> createFaceProfile(
            @AuthenticationPrincipal CustomUserDetails user, @PathVariable UUID homeId,
            @RequestParam("displayName") String displayName,
            @RequestParam(value = "userId", required = false) UUID memberUserId,
            @RequestParam(value = "doorDeviceId", required = false) UUID doorDeviceId,
            @RequestParam(value = "unlockEnabled", defaultValue = "true") boolean unlockEnabled,
            @RequestParam("video") MultipartFile video) {
        return ok(faceProfileService.create(user.getId(), homeId, displayName, memberUserId, doorDeviceId,
                unlockEnabled, video));
    }

    @PutMapping(value = "/face-profiles/{profileId}/sample", consumes = MediaType.MULTIPART_FORM_DATA_VALUE)
    @HomeAccessPolicy(AccessPolicyType.HOME_OWNER)
    public ApiResponse<FaceProfileResponse> replaceFaceSample(
            @AuthenticationPrincipal CustomUserDetails user, @PathVariable UUID homeId,
            @PathVariable UUID profileId, @RequestParam("video") MultipartFile video) {
        return ok(faceProfileService.replaceSample(user.getId(), homeId, profileId, video));
    }

    @PutMapping("/face-profiles/{profileId}")
    @HomeAccessPolicy(AccessPolicyType.HOME_OWNER)
    public ApiResponse<FaceProfileResponse> updateFaceProfile(
            @AuthenticationPrincipal CustomUserDetails user, @PathVariable UUID homeId,
            @PathVariable UUID profileId, @Valid @RequestBody FaceProfileUpdateRequest request) {
        return ok(faceProfileService.update(user.getId(), homeId, profileId, request));
    }

    @DeleteMapping("/face-profiles/{profileId}")
    @HomeAccessPolicy(AccessPolicyType.HOME_OWNER)
    public ApiResponse<Void> deleteFaceProfile(
            @AuthenticationPrincipal CustomUserDetails user, @PathVariable UUID homeId,
            @PathVariable UUID profileId) {
        faceProfileService.delete(user.getId(), homeId, profileId);
        return ApiResponse.<Void>builder().message("Đã xóa hồ sơ khuôn mặt").build();
    }

    @GetMapping("/face-profiles/{profileId}/sample")
    @HomeAccessPolicy(value = AccessPolicyType.HOME_OWNER, description = "Perception service downloads the face video")
    public ResponseEntity<Resource> downloadFaceSample(
            @AuthenticationPrincipal CustomUserDetails user, @PathVariable UUID homeId,
            @PathVariable UUID profileId) {
        FaceProfileService.FaceSample sample = faceProfileService.loadSample(user.getId(), homeId, profileId);
        return ResponseEntity.ok()
                .contentType(MediaType.parseMediaType(sample.contentType()))
                .header(HttpHeaders.CONTENT_DISPOSITION, "attachment; filename=\"" + sample.fileName() + "\"")
                .header("X-Sample-Version", String.valueOf(sample.sampleVersion()))
                .body(sample.resource());
    }

    @PutMapping("/face-profiles/{profileId}/training")
    @HomeAccessPolicy(value = AccessPolicyType.HOME_OWNER, description = "Perception service reports training")
    public ApiResponse<FaceProfileResponse> reportTraining(
            @AuthenticationPrincipal CustomUserDetails user, @PathVariable UUID homeId,
            @PathVariable UUID profileId, @Valid @RequestBody FaceTrainingReportRequest request) {
        return ok(faceProfileService.reportTraining(user.getId(), homeId, profileId, request));
    }

    @PostMapping("/face-recognitions")
    @HomeAccessPolicy(value = AccessPolicyType.HOME_OWNER, description = "Perception service reports a recognized face")
    public ApiResponse<FaceRecognitionResultResponse> reportRecognition(
            @AuthenticationPrincipal CustomUserDetails user, @PathVariable UUID homeId,
            @Valid @RequestBody FaceRecognitionReportRequest request) {
        return ok(faceProfileService.reportRecognition(user.getId(), homeId, request));
    }

    private static <T> ApiResponse<T> ok(T result) {
        return ApiResponse.<T>builder().result(result).build();
    }
}
