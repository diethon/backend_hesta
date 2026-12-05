package com.hesta.backend.controller;

import com.hesta.backend.dto.request.GestureSettingsUpdateRequest;
import com.hesta.backend.dto.request.GestureShortcutsUpdateRequest;
import com.hesta.backend.dto.response.ApiResponse;
import com.hesta.backend.dto.response.GestureCatalogResponse;
import com.hesta.backend.dto.response.GestureSettingsResponse;
import com.hesta.backend.dto.response.GestureTargetsResponse;
import com.hesta.backend.dto.response.HomeGestureShortcutsResponse;
import com.hesta.backend.security.CustomUserDetails;
import com.hesta.backend.security.policy.AccessPolicyType;
import com.hesta.backend.security.policy.HomeAccessPolicy;
import com.hesta.backend.service.GestureShortcutService;
import jakarta.validation.Valid;
import lombok.RequiredArgsConstructor;
import org.springframework.security.core.annotation.AuthenticationPrincipal;
import org.springframework.web.bind.annotation.DeleteMapping;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PutMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import java.util.UUID;

/**
 * Gesture AI: catalog (gestures + fixed default gestures), per-home user shortcuts and settings
 * (idle timeout, devices excluded from gesture control).
 * Read: any active home member (also used by the perception service). Write: home OWNER only.
 */
@RestController
@RequestMapping("/api/v1")
@RequiredArgsConstructor
public class GestureShortcutController {
    private final GestureShortcutService gestureShortcutService;

    @GetMapping("/gestures/catalog")
    @HomeAccessPolicy(value = AccessPolicyType.AUTHENTICATED, description = "Static gesture catalog")
    public ApiResponse<GestureCatalogResponse> getCatalog() {
        return ApiResponse.<GestureCatalogResponse>builder()
                .result(gestureShortcutService.getCatalog()).build();
    }

    @GetMapping("/homes/{homeId}/gesture-shortcuts")
    @HomeAccessPolicy(value = AccessPolicyType.HOME_ACCESS, description = "Members read, perception service syncs")
    public ApiResponse<HomeGestureShortcutsResponse> getShortcuts(
            @AuthenticationPrincipal CustomUserDetails userDetails,
            @PathVariable UUID homeId) {
        return ApiResponse.<HomeGestureShortcutsResponse>builder()
                .result(gestureShortcutService.getShortcuts(userDetails.getId(), homeId)).build();
    }

    @PutMapping("/homes/{homeId}/gesture-shortcuts")
    @HomeAccessPolicy(AccessPolicyType.HOME_OWNER)
    public ApiResponse<HomeGestureShortcutsResponse> updateShortcuts(
            @AuthenticationPrincipal CustomUserDetails userDetails,
            @PathVariable UUID homeId,
            @Valid @RequestBody GestureShortcutsUpdateRequest request) {
        return ApiResponse.<HomeGestureShortcutsResponse>builder()
                .result(gestureShortcutService.updateShortcuts(userDetails.getId(), homeId, request)).build();
    }

    @DeleteMapping("/homes/{homeId}/gesture-shortcuts")
    @HomeAccessPolicy(AccessPolicyType.HOME_OWNER)
    public ApiResponse<HomeGestureShortcutsResponse> resetShortcuts(
            @AuthenticationPrincipal CustomUserDetails userDetails,
            @PathVariable UUID homeId) {
        return ApiResponse.<HomeGestureShortcutsResponse>builder()
                .result(gestureShortcutService.resetShortcuts(userDetails.getId(), homeId)).build();
    }

    @GetMapping("/homes/{homeId}/gesture-targets")
    @HomeAccessPolicy(value = AccessPolicyType.HOME_ACCESS, description = "App screens, device registry of the perception service")
    public ApiResponse<GestureTargetsResponse> getTargets(
            @AuthenticationPrincipal CustomUserDetails userDetails,
            @PathVariable UUID homeId) {
        return ApiResponse.<GestureTargetsResponse>builder()
                .result(gestureShortcutService.getTargets(userDetails.getId(), homeId)).build();
    }

    @GetMapping("/homes/{homeId}/gesture-settings")
    @HomeAccessPolicy(value = AccessPolicyType.HOME_ACCESS, description = "Members read, perception service syncs")
    public ApiResponse<GestureSettingsResponse> getSettings(
            @AuthenticationPrincipal CustomUserDetails userDetails,
            @PathVariable UUID homeId) {
        return ApiResponse.<GestureSettingsResponse>builder()
                .result(gestureShortcutService.getSettings(userDetails.getId(), homeId)).build();
    }

    @PutMapping("/homes/{homeId}/gesture-settings")
    @HomeAccessPolicy(AccessPolicyType.HOME_OWNER)
    public ApiResponse<GestureSettingsResponse> updateSettings(
            @AuthenticationPrincipal CustomUserDetails userDetails,
            @PathVariable UUID homeId,
            @Valid @RequestBody GestureSettingsUpdateRequest request) {
        return ApiResponse.<GestureSettingsResponse>builder()
                .result(gestureShortcutService.updateSettings(userDetails.getId(), homeId, request)).build();
    }
}
