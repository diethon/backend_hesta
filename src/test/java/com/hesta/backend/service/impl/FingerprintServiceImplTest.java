package com.hesta.backend.service.impl;

import com.hesta.backend.dto.command.CommandResult;
import com.hesta.backend.dto.request.FingerprintEnrollRequest;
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
import com.hesta.backend.service.HomeAuthorizationService;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.ArgumentCaptor;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.mockito.junit.jupiter.MockitoSettings;
import org.mockito.quality.Strictness;

import java.time.OffsetDateTime;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyMap;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

@ExtendWith(MockitoExtension.class)
@MockitoSettings(strictness = Strictness.LENIENT)
class FingerprintServiceImplTest {
    @Mock HomeAuthorizationService authorization;
    @Mock HomeFingerprintRepository repository;
    @Mock DeviceRepository devices;
    @Mock DeviceCommandService commands;
    @Mock BiometricHomeSupport support;

    private FingerprintServiceImpl service;
    private final UUID userId = UUID.randomUUID();
    private final UUID homeId = UUID.randomUUID();
    private final UUID doorId = UUID.randomUUID();
    private Device door;

    @BeforeEach
    void setUp() {
        service = new FingerprintServiceImpl(authorization, repository, devices, commands, support);
        door = Device.builder().id(doorId).name("Cửa chính").deviceType("DOOR").build();
        when(support.requireDoor(homeId, doorId)).thenReturn(door);
        when(support.doors(homeId)).thenReturn(Map.of(doorId, door));
        when(support.members(homeId)).thenReturn(Map.of());
        when(repository.save(any(HomeFingerprint.class))).thenAnswer(inv -> {
            HomeFingerprint fp = inv.getArgument(0);
            if (fp.getId() == null) {
                fp.setId(UUID.randomUUID());
            }
            return fp;
        });
        when(commands.sendCommand(any(), any(), anyMap(), any()))
                .thenReturn(CompletableFuture.completedFuture(CommandResult.builder().success(true).build()));
    }

    private HomeFingerprint fingerprint(int slot, FingerprintStatus status) {
        return HomeFingerprint.builder().id(UUID.randomUUID()).homeId(homeId).deviceId(doorId).fingerprintId(slot)
                .label("Ngón " + slot).status(status).updatedAt(OffsetDateTime.now()).build();
    }

    @Test
    void nextFreeSlotFillsTheFirstGapAndFailsWhenFull() {
        assertThat(FingerprintServiceImpl.nextFreeSlot(List.of(1, 3), 162)).isEqualTo(2);
        assertThat(FingerprintServiceImpl.nextFreeSlot(List.of(), 162)).isEqualTo(1);
        assertThatThrownBy(() -> FingerprintServiceImpl.nextFreeSlot(List.of(1, 2), 3))
                .isInstanceOf(AppException.class)
                .extracting(e -> ((AppException) e).getErrorCode())
                .isEqualTo(ErrorCode.FINGERPRINT_SLOTS_FULL);
    }

    @Test
    void startEnrollmentReservesAFreeSlotAndSendsFpEnroll() {
        when(repository.findByDeviceIdAndStatusIn(eq(doorId), any()))
                .thenReturn(List.of(fingerprint(1, FingerprintStatus.ACTIVE), fingerprint(3, FingerprintStatus.ACTIVE)));

        FingerprintResponse response = service.startEnrollment(userId, homeId,
                new FingerprintEnrollRequest(doorId, " Ngón trỏ phải ", null));

        assertThat(response.status()).isEqualTo(FingerprintStatus.ENROLLING);
        assertThat(response.fingerprintId()).isEqualTo(2);
        assertThat(response.label()).isEqualTo("Ngón trỏ phải");
        assertThat(response.progressStep()).isEqualTo("SENDING");
        @SuppressWarnings("unchecked")
        ArgumentCaptor<Map<String, Object>> params = ArgumentCaptor.forClass(Map.class);
        verify(commands).sendCommand(eq(doorId), eq("FP_ENROLL"), params.capture(), eq(StateChangeSource.BIOMETRIC));
        assertThat(params.getValue()).containsEntry("fingerprintId", 2)
                .containsEntry("enrollmentId", response.id().toString());
        verify(authorization).requireOwner(userId, homeId);
    }

    @Test
    void startEnrollmentIsRejectedWhileAnotherEnrollmentRuns() {
        when(repository.findByDeviceIdAndStatusIn(eq(doorId), any()))
                .thenReturn(List.of(fingerprint(4, FingerprintStatus.ENROLLING)));

        assertThatThrownBy(() -> service.startEnrollment(userId, homeId,
                new FingerprintEnrollRequest(doorId, "Mẹ", null)))
                .isInstanceOf(AppException.class)
                .extracting(e -> ((AppException) e).getErrorCode())
                .isEqualTo(ErrorCode.FINGERPRINT_ENROLL_BUSY);
        verify(commands, never()).sendCommand(any(), any(), anyMap(), any());
    }

    @Test
    void staleEnrollmentDoesNotBlockANewOne() {
        HomeFingerprint stale = fingerprint(4, FingerprintStatus.ENROLLING);
        stale.setUpdatedAt(OffsetDateTime.now().minusMinutes(5));
        when(repository.findByDeviceIdAndStatusIn(eq(doorId), any())).thenReturn(List.of(stale));

        FingerprintResponse response = service.startEnrollment(userId, homeId,
                new FingerprintEnrollRequest(doorId, "Bố", null));

        assertThat(stale.getStatus()).isEqualTo(FingerprintStatus.FAILED);
        assertThat(response.fingerprintId()).isEqualTo(1);
    }

    @Test
    void progressAndSuccessEventsFollowTheEnrollmentId() {
        HomeFingerprint enrolling = fingerprint(2, FingerprintStatus.ENROLLING);
        when(repository.findById(enrolling.getId())).thenReturn(Optional.of(enrolling));

        Map<String, Object> progress = new LinkedHashMap<>();
        progress.put("event", "ENROLL_PROGRESS");
        progress.put("step", "PLACE_FINGER_2");
        progress.put("fingerprintId", 2);
        progress.put("enrollmentId", enrolling.getId().toString());
        service.handleNodeEvent(doorId, progress);
        assertThat(enrolling.getProgressStep()).isEqualTo("PLACE_FINGER_2");
        assertThat(enrolling.getStatus()).isEqualTo(FingerprintStatus.ENROLLING);

        Map<String, Object> success = new LinkedHashMap<>(progress);
        success.put("event", "ENROLL_SUCCESS");
        success.put("step", "DONE");
        service.handleNodeEvent(doorId, success);
        assertThat(enrolling.getStatus()).isEqualTo(FingerprintStatus.ACTIVE);
        assertThat(enrolling.getProgressStep()).isEqualTo("DONE");
    }

    @Test
    void duplicateFingerFailsTheEnrollmentWithAReadableMessage() {
        HomeFingerprint enrolling = fingerprint(2, FingerprintStatus.ENROLLING);
        when(repository.findById(enrolling.getId())).thenReturn(Optional.of(enrolling));

        service.handleNodeEvent(doorId, Map.of("event", "ENROLL_FAILED", "step", "DUPLICATE",
                "detail", "Van tay da ton tai (ID #5)", "fingerprintId", 2,
                "enrollmentId", enrolling.getId().toString()));

        assertThat(enrolling.getStatus()).isEqualTo(FingerprintStatus.FAILED);
        assertThat(enrolling.getMessage()).contains("đã được đăng ký").contains("#5");
    }

    @Test
    void offlineDoorFailsAnEnrollmentThatWasNeverDelivered() {
        HomeFingerprint enrolling = fingerprint(2, FingerprintStatus.ENROLLING);
        enrolling.setProgressStep("SENDING");
        when(repository.findById(enrolling.getId())).thenReturn(Optional.of(enrolling));

        service.onEnrollCommandResult(enrolling.getId(),
                CommandResult.builder().success(false).errorCode("DEVICE_OFFLINE").build(), null);

        assertThat(enrolling.getStatus()).isEqualTo(FingerprintStatus.FAILED);
        assertThat(enrolling.getMessage()).contains("ngoại tuyến");
    }

    @Test
    void unlockEventIsLoggedForTheFingerOwner() {
        HomeFingerprint active = fingerprint(7, FingerprintStatus.ACTIVE);
        active.setLabel("Ngón cái - Mẹ");
        when(repository.findFirstByDeviceIdAndFingerprintIdAndStatusIn(eq(doorId), eq(7), any()))
                .thenReturn(Optional.of(active));

        service.handleNodeEvent(doorId, Map.of("event", "UNLOCK_SUCCESS", "fingerprintId", 7, "confidence", 120));

        ArgumentCaptor<BiometricAccessLog> logged = ArgumentCaptor.forClass(BiometricAccessLog.class);
        verify(support).record(logged.capture());
        assertThat(logged.getValue().getMethod()).isEqualTo(BiometricMethod.FINGERPRINT);
        assertThat(logged.getValue().getResult()).isEqualTo(BiometricAccessLog.UNLOCKED);
        assertThat(logged.getValue().getPersonLabel()).isEqualTo("Ngón cái - Mẹ");
        assertThat(logged.getValue().getHomeId()).isEqualTo(homeId);
        assertThat(active.getLastUsedAt()).isNotNull();
    }
}
