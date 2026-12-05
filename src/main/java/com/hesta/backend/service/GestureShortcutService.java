package com.hesta.backend.service;

import com.hesta.backend.dto.request.GestureSettingsUpdateRequest;
import com.hesta.backend.dto.request.GestureShortcutsUpdateRequest;
import com.hesta.backend.dto.response.GestureCatalogResponse;
import com.hesta.backend.dto.response.GestureSettingsResponse;
import com.hesta.backend.dto.response.GestureTargetsResponse;
import com.hesta.backend.dto.response.HomeGestureShortcutsResponse;

import java.util.UUID;

/**
 * Gesture AI: fixed default gestures + per-home user shortcuts (own gestures that select a specific
 * device, run a scene or switch a device group on/off).
 */
public interface GestureShortcutService {
    GestureCatalogResponse getCatalog();

    HomeGestureShortcutsResponse getShortcuts(UUID userId, UUID homeId);

    HomeGestureShortcutsResponse updateShortcuts(UUID userId, UUID homeId, GestureShortcutsUpdateRequest request);

    HomeGestureShortcutsResponse resetShortcuts(UUID userId, UUID homeId);

    GestureTargetsResponse getTargets(UUID userId, UUID homeId);

    /** Idle timeout of gesture control + devices excluded from gesture control. */
    GestureSettingsResponse getSettings(UUID userId, UUID homeId);

    GestureSettingsResponse updateSettings(UUID userId, UUID homeId, GestureSettingsUpdateRequest request);
}
