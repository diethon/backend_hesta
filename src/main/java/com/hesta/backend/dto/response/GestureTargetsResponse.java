package com.hesta.backend.dto.response;

import java.util.List;
import java.util.UUID;

/**
 * What gestures can target in a home: devices the gesture system can control (with their gesture type,
 * room and node), scenes and device groups. Used by the SYNA app and the perception service.
 */
public record GestureTargetsResponse(
        UUID homeId,
        List<DeviceTarget> devices,
        List<NamedTarget> scenes,
        List<NamedTarget> groups) {

    /**
     * defaultDevice: reachable with the default gestures - every enabled light (left hand 1 finger, then right-hand
     * FINGER_GUN for the next light) and, for AC / fan / rolling door / curtain, the first device added (left hand 2-5 fingers).
     * Water pumps are never default devices (no finger): they are selected with a shortcut.
     * Devices are ordered by gesture type (finger order), then by the order they were added.
     * gestureEnabled: false when the owner turned gesture control off for this device (gesture settings);
     * such a device is never a default device and cannot get a shortcut.
     */
    public record DeviceTarget(UUID id, String name, String deviceType, String gestureType,
                               UUID roomId, String roomName, UUID nodeId, boolean defaultDevice,
                               boolean gestureEnabled) {
    }

    public record NamedTarget(UUID id, String name) {
    }
}
