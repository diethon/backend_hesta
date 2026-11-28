package com.hesta.backend.service.impl;

import com.hesta.backend.dto.command.CommandResult;
import com.hesta.backend.dto.request.FingerprintEnrollRequest;
import com.hesta.backend.dto.request.FingerprintSyncRequest;
import com.hesta.backend.dto.request.FingerprintUpdateRequest;
import com.hesta.backend.dto.response.BiometricMemberResponse;
import com.hesta.backend.dto.response.FingerprintResponse;
import com.hesta.backend.entity.BiometricAccessLog;
import com.hesta.backend.entity.Device;
import com.hesta.backend.entity.HomeFingerprint;
import com.hesta.backend.enums.BiometricMethod;
import com.hesta.backend.enums.FingerprintStatus;
import com.hesta.backend.enums.StateChangeSource;
import com.hesta.backend.exception.AppException;
import com.hesta.backend.exception.ErrorCode;
import com.hesta.backend.repository.DeviceRepository;
import com.hesta.backend.repository.HomeFingerprintRepository;
import com.hesta.backend.service.DeviceCommandService;
import com.hesta.backend.service.FingerprintService;
import com.hesta.backend.service.HomeAuthorizationService;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.Collection;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.TimeUnit;

@Slf4j
@Service
@RequiredArgsConstructor
public class FingerprintServiceImpl implements FingerprintService {
    static final List<FingerprintStatus> LIVE = List.of(FingerprintStatus.ENROLLING, FingerprintStatus.ACTIVE);
    static final String STEP_SENDING = "SENDING";
    static final String STEP_DONE = "DONE";

    private final HomeAuthorizationService authorizationService;
    private final HomeFingerprintRepository fingerprintRepository;
    private final DeviceRepository deviceRepository;
    private final DeviceCommandService deviceCommandService;
    private final BiometricHomeSupport support;

    /** AS608 capacity reported by the sensor; usable slots are 1..capacity-1. */
    @Value("${hesta.biometrics.fingerprint.capacity:162}")
    private int sensorCapacity = 162;

    /** An enrollment without any progress for this long is considered failed. */
    @Value("${hesta.biometrics.fingerprint.enroll-timeout-seconds:60}")
    private long enrollTimeoutSeconds = 60;

    @Value("${hesta.biometrics.command-wait-seconds:10}")
    private long commandWaitSeconds = 10;

    // ------------------------------------------------------------------ queries

    @Override
    @Transactional
    public List<FingerprintResponse> list(UUID userId, UUID homeId) {
        authorizationService.requireAccess(userId, homeId);
        List<HomeFingerprint> all = fingerprintRepository.findByHomeIdOrderByCreatedAtAsc(homeId);
        all.forEach(this::expireIfStale);
        return toResponses(homeId, all);
    }

    @Override
    @Transactional
    public FingerprintResponse get(UUID userId, UUID homeId, UUID fingerprintId) {
        authorizationService.requireAccess(userId, homeId);
        HomeFingerprint fp = load(homeId, fingerprintId);
        expireIfStale(fp);
        return toResponses(homeId, List.of(fp)).get(0);
    }

    // ------------------------------------------------------------------ commands

    @Override
    public FingerprintResponse startEnrollment(UUID userId, UUID homeId, FingerprintEnrollRequest request) {
        authorizationService.requireOwner(userId, homeId);
        Device door = support.requireDoor(homeId, request.doorDeviceId());
        UUID memberId = support.requireMemberOrNull(homeId, request.userId());

        List<HomeFingerprint> live = fingerprintRepository.findByDeviceIdAndStatusIn(door.getId(), LIVE);
        for (HomeFingerprint fp : live) {
            if (expireIfStale(fp)) {
                fingerprintRepository.save(fp);
            }
        }
        if (live.stream().anyMatch(fp -> fp.getStatus() == FingerprintStatus.ENROLLING)) {
            throw new AppException(ErrorCode.FINGERPRINT_ENROLL_BUSY);
        }
        int slot = nextFreeSlot(live.stream()
                .filter(fp -> fp.getStatus() == FingerprintStatus.ACTIVE)
                .map(HomeFingerprint::getFingerprintId)
                .toList(), sensorCapacity);

        HomeFingerprint fp = fingerprintRepository.save(HomeFingerprint.builder()
                .homeId(homeId)
                .deviceId(door.getId())
                .fingerprintId(slot)
                .userId(memberId)
                .label(request.label().trim())
                .status(FingerprintStatus.ENROLLING)
                .progressStep(STEP_SENDING)
                .createdBy(userId)
                .build());

        UUID enrollmentId = fp.getId();
        deviceCommandService.sendCommand(door.getId(), "FP_ENROLL",
                        new LinkedHashMap<>(Map.of("fingerprintId", slot, "enrollmentId", enrollmentId.toString())),
                        StateChangeSource.BIOMETRIC)
                .whenComplete((result, error) -> onEnrollCommandResult(enrollmentId, result, error));
        return toResponses(homeId, List.of(fp)).get(0);
    }

    /** Fails the enrollment when the node never received FP_ENROLL (offline, broker down). */
    void onEnrollCommandResult(UUID enrollmentId, CommandResult result, Throwable error) {
        if (error == null && result != null && (result.isSuccess() || !"DEVICE_OFFLINE".equals(result.getErrorCode()))) {
            return; // delivered (an ACK timeout alone is fine: progress events follow on /event)
        }
        fingerprintRepository.findById(enrollmentId).ifPresent(fp -> {
            if (fp.getStatus() == FingerprintStatus.ENROLLING && STEP_SENDING.equals(fp.getProgressStep())) {
                fp.setStatus(FingerprintStatus.FAILED);
                fp.setMessage(commandFailureMessage(result, error));
                fingerprintRepository.save(fp);
            }
        });
    }

    @Override
    public FingerprintResponse cancelEnrollment(UUID userId, UUID homeId, UUID fingerprintId) {
        authorizationService.requireOwner(userId, homeId);
        HomeFingerprint fp = load(homeId, fingerprintId);
        if (fp.getStatus() != FingerprintStatus.ENROLLING) {
            throw new AppException(ErrorCode.FINGERPRINT_NOT_ENROLLING);
        }
        fp.setStatus(FingerprintStatus.CANCELLED);
        fp.setMessage("Đã hủy đăng ký");
        fingerprintRepository.save(fp);
        deviceCommandService.sendCommand(fp.getDeviceId(), "FP_CANCEL",
                new LinkedHashMap<>(Map.of("enrollmentId", fp.getId().toString())), StateChangeSource.BIOMETRIC);
        return toResponses(homeId, List.of(fp)).get(0);
    }

    @Override
    @Transactional
    public FingerprintResponse update(UUID userId, UUID homeId, UUID fingerprintId, FingerprintUpdateRequest request) {
        authorizationService.requireOwner(userId, homeId);
        HomeFingerprint fp = load(homeId, fingerprintId);
        fp.setLabel(request.label().trim());
        fp.setUserId(support.requireMemberOrNull(homeId, request.userId()));
        return toResponses(homeId, List.of(fingerprintRepository.save(fp))).get(0);
    }

    @Override
    public void delete(UUID userId, UUID homeId, UUID fingerprintId) {
        authorizationService.requireOwner(userId, homeId);
        HomeFingerprint fp = load(homeId, fingerprintId);
        if (fp.getStatus() == FingerprintStatus.ENROLLING) {
            deviceCommandService.sendCommand(fp.getDeviceId(), "FP_CANCEL",
                    new LinkedHashMap<>(Map.of("enrollmentId", fp.getId().toString())), StateChangeSource.BIOMETRIC);
        } else if (fp.getStatus() == FingerprintStatus.ACTIVE) {
            // The template lives in the sensor: only forget it once the node received the delete
            CommandResult result = awaitCommand(fp.getDeviceId(), "FP_DELETE",
                    Map.of("fingerprintId", fp.getFingerprintId()));
            if (result == null || !result.isSuccess()) {
                throw new AppException(ErrorCode.DEVICE_OFFLINE);
            }
        }
        fingerprintRepository.delete(fp);
    }

    @Override
    public void sync(UUID userId, UUID homeId, FingerprintSyncRequest request) {
        authorizationService.requireOwner(userId, homeId);
        Device door = support.requireDoor(homeId, request.doorDeviceId());
        CommandResult result = awaitCommand(door.getId(), "FP_LIST", Map.of());
        if (result == null || !result.isSuccess()) {
            throw new AppException(ErrorCode.DEVICE_OFFLINE);
        }
    }

    private CommandResult awaitCommand(UUID deviceId, String action, Map<String, Object> params) {
        try {
            return deviceCommandService.sendCommand(deviceId, action, new LinkedHashMap<>(params), StateChangeSource.BIOMETRIC)
                    .get(commandWaitSeconds, TimeUnit.SECONDS);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return null;
        } catch (Exception e) {
            log.warn("Fingerprint command {} to {} failed: {}", action, deviceId, e.getMessage());
            return null;
        }
    }

    // ------------------------------------------------------------------ node events

    @Override
    @Transactional
    public void handleNodeEvent(UUID deviceId, Map<String, Object> event) {
        String type = upper(event.get("event"));
        if (type == null || deviceId == null) {
            return;
        }
        Integer slot = intValue(event.get("fingerprintId"));
        String step = upper(event.get("step"));
        String detail = event.get("detail") != null ? event.get("detail").toString() : null;
        Double confidence = event.get("confidence") instanceof Number n ? n.doubleValue() : null;

        switch (type) {
            case "ENROLL_PROGRESS" -> findEnrollment(deviceId, event, slot).ifPresent(fp -> {
                if ("IN_PROGRESS".equals(step)) {
                    return;
                }
                fp.setProgressStep(step);
                fp.setMessage(detail);
                fingerprintRepository.save(fp);
            });
            case "ENROLL_SUCCESS" -> {
                Optional<HomeFingerprint> enrolling = findEnrollment(deviceId, event, slot);
                if (enrolling.isPresent()) {
                    HomeFingerprint fp = enrolling.get();
                    fp.setStatus(FingerprintStatus.ACTIVE);
                    fp.setProgressStep(STEP_DONE);
                    fp.setMessage(null);
                    if (slot != null) {
                        fp.setFingerprintId(slot);
                    }
                    fingerprintRepository.save(fp);
                } else if (slot != null) {
                    ensurePlaceholder(deviceId, slot, "đăng ký tại thiết bị");
                }
            }
            case "ENROLL_FAILED" -> {
                findEnrollment(deviceId, event, slot).ifPresent(fp -> {
                    fp.setStatus("CANCELLED".equals(step) ? FingerprintStatus.CANCELLED : FingerprintStatus.FAILED);
                    fp.setProgressStep(step);
                    fp.setMessage(enrollFailureMessage(step, detail));
                    fingerprintRepository.save(fp);
                });
                if ("SLOT_OCCUPIED".equals(step) && slot != null) {
                    // The sensor holds a template unknown to the backend: show it so the next enrollment skips it
                    ensurePlaceholder(deviceId, slot, "chưa đặt tên");
                }
            }
            case "DELETED" -> {
                if (slot != null) {
                    fingerprintRepository.findFirstByDeviceIdAndFingerprintIdAndStatusIn(deviceId, slot,
                                    List.of(FingerprintStatus.ACTIVE))
                            .ifPresent(fingerprintRepository::delete);
                }
            }
            case "CLEARED" -> fingerprintRepository.deleteAll(
                    fingerprintRepository.findByDeviceIdAndStatus(deviceId, FingerprintStatus.ACTIVE));
            case "LIST" -> reconcile(deviceId, event.get("ids"));
            case "UNLOCK_SUCCESS" -> {
                Optional<HomeFingerprint> owner = slot == null ? Optional.empty()
                        : fingerprintRepository.findFirstByDeviceIdAndFingerprintIdAndStatusIn(deviceId, slot,
                        List.of(FingerprintStatus.ACTIVE));
                owner.ifPresent(fp -> {
                    fp.setLastUsedAt(OffsetDateTime.now());
                    fingerprintRepository.save(fp);
                });
                logAccess(deviceId, BiometricAccessLog.UNLOCKED, slot, owner.orElse(null), confidence, null);
            }
            case "UNLOCK_FAILED" -> logAccess(deviceId, BiometricAccessLog.REJECTED, null, null, confidence, detail);
            case "LOCKOUT" -> logAccess(deviceId, BiometricAccessLog.LOCKOUT, null, null, null,
                    "Sai vân tay quá nhiều lần, tạm khóa quét");
            default -> log.debug("Ignoring fingerprint event {} of device {}", type, deviceId);
        }
    }

    private Optional<HomeFingerprint> findEnrollment(UUID deviceId, Map<String, Object> event, Integer slot) {
        UUID enrollmentId = uuidValue(event.get("enrollmentId"));
        if (enrollmentId != null) {
            Optional<HomeFingerprint> byId = fingerprintRepository.findById(enrollmentId)
                    .filter(fp -> fp.getDeviceId().equals(deviceId) && fp.getStatus() == FingerprintStatus.ENROLLING);
            if (byId.isPresent()) {
                return byId;
            }
            return Optional.empty(); // a finished / cancelled session: never touch another enrollment
        }
        if (slot == null) {
            return Optional.empty();
        }
        return fingerprintRepository.findFirstByDeviceIdAndFingerprintIdAndStatusIn(deviceId, slot,
                List.of(FingerprintStatus.ENROLLING));
    }

    /** Make the table match the slots the sensor really holds. */
    private void reconcile(UUID deviceId, Object idsValue) {
        if (!(idsValue instanceof Collection<?> raw)) {
            return;
        }
        Set<Integer> sensorSlots = new HashSet<>();
        raw.forEach(v -> {
            Integer id = intValue(v);
            if (id != null) {
                sensorSlots.add(id);
            }
        });
        List<HomeFingerprint> active = fingerprintRepository.findByDeviceIdAndStatus(deviceId, FingerprintStatus.ACTIVE);
        Set<Integer> known = new HashSet<>();
        for (HomeFingerprint fp : active) {
            if (sensorSlots.contains(fp.getFingerprintId())) {
                known.add(fp.getFingerprintId());
            } else {
                fingerprintRepository.delete(fp); // removed on the device (Serial 'fp delete', sensor replaced...)
            }
        }
        for (Integer slot : sensorSlots) {
            if (!known.contains(slot)) {
                ensurePlaceholder(deviceId, slot, "chưa đặt tên");
            }
        }
    }

    private void ensurePlaceholder(UUID deviceId, int slot, String note) {
        if (fingerprintRepository.findFirstByDeviceIdAndFingerprintIdAndStatusIn(deviceId, slot, LIVE).isPresent()) {
            return;
        }
        UUID homeId = homeIdOf(deviceId);
        if (homeId == null) {
            return;
        }
        fingerprintRepository.save(HomeFingerprint.builder()
                .homeId(homeId)
                .deviceId(deviceId)
                .fingerprintId(slot)
                .label("Vân tay #" + slot + " (" + note + ")")
                .status(FingerprintStatus.ACTIVE)
                .progressStep(STEP_DONE)
                .build());
    }

    private void logAccess(UUID deviceId, String result, Integer slot, HomeFingerprint owner, Double confidence,
                           String detail) {
        UUID homeId = owner != null ? owner.getHomeId() : homeIdOf(deviceId);
        if (homeId == null) {
            return;
        }
        support.record(BiometricAccessLog.builder()
                .homeId(homeId)
                .deviceId(deviceId)
                .method(BiometricMethod.FINGERPRINT)
                .result(result)
                .fingerprintId(slot)
                .userId(owner != null ? owner.getUserId() : null)
                .personLabel(owner != null ? owner.getLabel() : null)
                .confidence(confidence)
                .detail(detail)
                .build());
    }

    private UUID homeIdOf(UUID deviceId) {
        Optional<Device> withRoom = deviceRepository.findByIdWithRoomHome(deviceId);
        if (withRoom.isPresent() && withRoom.get().getRoom() != null && withRoom.get().getRoom().getHome() != null) {
            return withRoom.get().getRoom().getHome().getId();
        }
        return deviceRepository.findByIdWithNode(deviceId)
                .filter(d -> d.getNode() != null && d.getNode().getHome() != null)
                .map(d -> d.getNode().getHome().getId())
                .orElse(null);
    }

    // ------------------------------------------------------------------ helpers

    /** Smallest slot in 1..capacity-1 not used by an active fingerprint. */
    static int nextFreeSlot(Collection<Integer> usedSlots, int capacity) {
        Set<Integer> used = new HashSet<>(usedSlots);
        for (int slot = 1; slot < capacity; slot++) {
            if (!used.contains(slot)) {
                return slot;
            }
        }
        throw new AppException(ErrorCode.FINGERPRINT_SLOTS_FULL);
    }

    /** An ENROLLING row without progress for too long becomes FAILED. Returns true when changed. */
    boolean expireIfStale(HomeFingerprint fp) {
        if (fp.getStatus() != FingerprintStatus.ENROLLING || fp.getUpdatedAt() == null) {
            return false;
        }
        if (fp.getUpdatedAt().isAfter(OffsetDateTime.now().minusSeconds(enrollTimeoutSeconds))) {
            return false;
        }
        fp.setStatus(FingerprintStatus.FAILED);
        fp.setMessage(STEP_SENDING.equals(fp.getProgressStep())
                ? "Cửa không phản hồi (thiết bị offline hoặc firmware chưa hỗ trợ đăng ký từ app)"
                : "Hết thời gian chờ đặt ngón tay. Hãy thử lại.");
        return true;
    }

    static String enrollFailureMessage(String code, String detail) {
        if (code == null) {
            return detail != null ? detail : "Đăng ký vân tay thất bại";
        }
        return switch (code) {
            case "TIMEOUT" -> "Hết thời gian chờ đặt ngón tay. Hãy thử lại.";
            case "DUPLICATE" -> "Vân tay này đã được đăng ký trước đó"
                    + (detail != null && detail.contains("#") ? " (" + detail.substring(detail.indexOf('#')).replace(")", "") + ")" : "") + ".";
            case "CANCELLED" -> "Đã hủy đăng ký.";
            case "SENSOR_NOT_READY" -> "Cảm biến vân tay chưa sẵn sàng (kiểm tra dây nối cảm biến).";
            case "MEMORY_FULL" -> "Bộ nhớ cảm biến vân tay đã đầy.";
            case "SLOT_OCCUPIED" -> "Vị trí lưu đã có vân tay khác trong cảm biến. Hãy thử lại.";
            case "INVALID_SLOT" -> "Vị trí lưu vượt quá dung lượng cảm biến.";
            case "BUSY" -> "Cảm biến đang đăng ký một vân tay khác.";
            case "STORE_FAILED" -> "Không lưu được vân tay vào cảm biến.";
            default -> detail != null ? detail : "Đăng ký vân tay thất bại.";
        };
    }

    private static String commandFailureMessage(CommandResult result, Throwable error) {
        if (result != null && "DEVICE_OFFLINE".equals(result.getErrorCode())) {
            return "Cửa đang ngoại tuyến, không gửi được lệnh đăng ký.";
        }
        String reason = error != null ? error.getMessage() : (result != null ? result.getMessage() : null);
        return "Không gửi được lệnh tới cửa" + (reason != null ? ": " + reason : ".");
    }

    private HomeFingerprint load(UUID homeId, UUID fingerprintId) {
        return fingerprintRepository.findByIdAndHomeId(fingerprintId, homeId)
                .orElseThrow(() -> new AppException(ErrorCode.FINGERPRINT_NOT_FOUND));
    }

    private List<FingerprintResponse> toResponses(UUID homeId, List<HomeFingerprint> fingerprints) {
        Map<UUID, Device> doors = support.doors(homeId);
        Map<UUID, BiometricMemberResponse> members = support.members(homeId);
        List<FingerprintResponse> out = new ArrayList<>(fingerprints.size());
        for (HomeFingerprint fp : fingerprints) {
            Device door = doors.get(fp.getDeviceId());
            BiometricMemberResponse member = fp.getUserId() != null ? members.get(fp.getUserId()) : null;
            out.add(new FingerprintResponse(fp.getId(), fp.getDeviceId(), door != null ? door.getName() : null,
                    fp.getFingerprintId(), fp.getUserId(), member != null ? member.fullName() : null, fp.getLabel(),
                    fp.getStatus(), fp.getProgressStep(), fp.getMessage(), fp.getLastUsedAt(), fp.getCreatedAt(),
                    fp.getUpdatedAt()));
        }
        return out;
    }

    private static String upper(Object value) {
        return value == null ? null : value.toString().trim().toUpperCase(Locale.ROOT);
    }

    static Integer intValue(Object value) {
        if (value instanceof Number n) {
            return n.intValue();
        }
        if (value != null) {
            try {
                return Integer.parseInt(value.toString().trim());
            } catch (NumberFormatException ignored) {
                return null;
            }
        }
        return null;
    }

    private static UUID uuidValue(Object value) {
        if (value == null || value.toString().isBlank()) {
            return null;
        }
        try {
            return UUID.fromString(value.toString().trim());
        } catch (IllegalArgumentException e) {
            return null;
        }
    }
}
