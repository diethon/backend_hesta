package com.hesta.backend.service.impl;

import com.hesta.backend.dto.event.BiometricAccessEvent;
import com.hesta.backend.dto.response.BiometricDoorResponse;
import com.hesta.backend.dto.response.BiometricMemberResponse;
import com.hesta.backend.entity.BiometricAccessLog;
import com.hesta.backend.entity.Device;
import com.hesta.backend.entity.HomeMember;
import com.hesta.backend.enums.MemberStatus;
import com.hesta.backend.exception.AppException;
import com.hesta.backend.exception.ErrorCode;
import com.hesta.backend.repository.BiometricAccessLogRepository;
import com.hesta.backend.repository.DeviceRepository;
import com.hesta.backend.repository.HomeMemberRepository;
import lombok.RequiredArgsConstructor;
import org.springframework.context.ApplicationEventPublisher;
import org.springframework.stereotype.Component;

import java.time.OffsetDateTime;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.UUID;

/** Shared lookups of the biometric services: doors and members of a home, access logging. */
@Component
@RequiredArgsConstructor
public class BiometricHomeSupport {
    /** Device types a fingerprint sensor / face unlock can open. */
    static final Set<String> DOOR_TYPES = Set.of("DOOR", "MAIN_DOOR", "SMART_LOCK", "LOCK", "GATE");

    private final DeviceRepository deviceRepository;
    private final HomeMemberRepository homeMemberRepository;
    private final BiometricAccessLogRepository accessLogRepository;
    private final ApplicationEventPublisher eventPublisher;

    static boolean isDoor(Device device) {
        return device != null && !device.isDeleted() && device.getDeviceType() != null
                && DOOR_TYPES.contains(device.getDeviceType().trim().toUpperCase(Locale.ROOT));
    }

    /** Doors of the home keyed by id, in creation order. */
    public Map<UUID, Device> doors(UUID homeId) {
        Map<UUID, Device> doors = new LinkedHashMap<>();
        for (Device device : deviceRepository.findByHomeIdWithRoomAndNode(homeId)) {
            if (isDoor(device)) {
                doors.put(device.getId(), device);
            }
        }
        return doors;
    }

    public List<BiometricDoorResponse> doorResponses(Map<UUID, Device> doors) {
        return doors.values().stream()
                .map(d -> new BiometricDoorResponse(d.getId(), d.getName(), d.getDeviceType(),
                        d.getRoom() != null ? d.getRoom().getName() : null,
                        d.getStatus() != null ? d.getStatus().name() : null))
                .toList();
    }

    public Device requireDoor(UUID homeId, UUID deviceId) {
        Device door = deviceId == null ? null : doors(homeId).get(deviceId);
        if (door == null) {
            throw new AppException(ErrorCode.BIOMETRIC_DOOR_INVALID);
        }
        return door;
    }

    /** Active members of the home: userId -> full name. */
    public Map<UUID, BiometricMemberResponse> members(UUID homeId) {
        Map<UUID, BiometricMemberResponse> members = new LinkedHashMap<>();
        for (HomeMember member : homeMemberRepository.findByHomeIdWithUser(homeId)) {
            if (member.getStatus() == MemberStatus.ACTIVE && member.getUser() != null) {
                members.put(member.getUser().getId(), new BiometricMemberResponse(
                        member.getUser().getId(), member.getUser().getFullName(), member.getUser().getEmail()));
            }
        }
        return members;
    }

    /** Null stays null (nobody); otherwise the user must be an active member of the home. */
    public UUID requireMemberOrNull(UUID homeId, UUID userId) {
        if (userId == null) {
            return null;
        }
        boolean active = homeMemberRepository.findByHomeIdAndUserId(homeId, userId)
                .map(m -> m.getStatus() == MemberStatus.ACTIVE)
                .orElse(false);
        if (!active) {
            throw new AppException(ErrorCode.BIOMETRIC_MEMBER_INVALID);
        }
        return userId;
    }

    /** Store the attempt and publish {@link BiometricAccessEvent} for per-person automation. */
    public void record(BiometricAccessLog entry) {
        BiometricAccessLog saved = accessLogRepository.save(entry);
        eventPublisher.publishEvent(new BiometricAccessEvent(
                saved.getHomeId(), saved.getMethod(), saved.getResult(), saved.getUserId(),
                saved.getFaceProfileId(), saved.getFingerprintId(), saved.getPersonLabel(), saved.getDeviceId(),
                saved.getConfidence(), saved.getCreatedAt() != null ? saved.getCreatedAt() : OffsetDateTime.now()));
    }
}
