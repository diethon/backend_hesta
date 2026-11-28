package com.hesta.backend.service.impl;

import com.hesta.backend.dto.command.CommandResult;
import com.hesta.backend.dto.request.FaceRecognitionReportRequest;
import com.hesta.backend.dto.request.FaceTrainingReportRequest;
import com.hesta.backend.dto.response.FaceProfileResponse;
import com.hesta.backend.dto.response.FaceRecognitionResultResponse;
import com.hesta.backend.entity.BiometricAccessLog;
import com.hesta.backend.entity.Device;
import com.hesta.backend.entity.HomeFaceProfile;
import com.hesta.backend.enums.FaceProfileStatus;
import com.hesta.backend.enums.StateChangeSource;
import com.hesta.backend.exception.AppException;
import com.hesta.backend.exception.ErrorCode;
import com.hesta.backend.repository.HomeFaceProfileRepository;
import com.hesta.backend.service.DeviceCommandService;
import com.hesta.backend.service.HomeAuthorizationService;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.junit.jupiter.api.io.TempDir;
import org.mockito.ArgumentCaptor;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.mockito.junit.jupiter.MockitoSettings;
import org.mockito.quality.Strictness;
import org.springframework.mock.web.MockMultipartFile;
import org.springframework.test.util.ReflectionTestUtils;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyMap;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

@ExtendWith(MockitoExtension.class)
@MockitoSettings(strictness = Strictness.LENIENT)
class FaceProfileServiceImplTest {
    @Mock HomeAuthorizationService authorization;
    @Mock HomeFaceProfileRepository repository;
    @Mock DeviceCommandService commands;
    @Mock BiometricHomeSupport support;
    @TempDir Path storage;

    private FaceProfileServiceImpl service;
    private final UUID userId = UUID.randomUUID();
    private final UUID homeId = UUID.randomUUID();
    private final UUID doorId = UUID.randomUUID();

    @BeforeEach
    void setUp() {
        service = new FaceProfileServiceImpl(authorization, repository, commands, support);
        ReflectionTestUtils.setField(service, "storageDir", storage.toString());
        Device door = Device.builder().id(doorId).name("Cửa chính").deviceType("DOOR").build();
        when(support.requireDoor(homeId, doorId)).thenReturn(door);
        when(support.doors(homeId)).thenReturn(Map.of(doorId, door));
        when(support.members(homeId)).thenReturn(Map.of());
        when(repository.save(any(HomeFaceProfile.class))).thenAnswer(inv -> {
            HomeFaceProfile p = inv.getArgument(0);
            if (p.getId() == null) {
                p.setId(UUID.randomUUID());
            }
            return p;
        });
        when(commands.sendCommand(any(), any(), anyMap(), any()))
                .thenReturn(CompletableFuture.completedFuture(CommandResult.builder().success(true).build()));
    }

    private HomeFaceProfile trainedProfile() {
        return HomeFaceProfile.builder().id(UUID.randomUUID()).homeId(homeId).displayName("Toàn")
                .status(FaceProfileStatus.TRAINED).unlockEnabled(true).doorDeviceId(doorId)
                .sampleVersion(1).trainedVersion(1).build();
    }

    @Test
    void createStoresTheVideoAndWaitsForTraining() throws Exception {
        var video = new MockMultipartFile("video", "face.mp4", "video/mp4", new byte[]{1, 2, 3});

        FaceProfileResponse response = service.create(userId, homeId, " Toàn ", null, doorId, true, video);

        assertThat(response.status()).isEqualTo(FaceProfileStatus.PENDING_TRAINING);
        assertThat(response.displayName()).isEqualTo("Toàn");
        assertThat(response.hasSample()).isTrue();
        assertThat(response.doorName()).isEqualTo("Cửa chính");
        Path stored = storage.resolve(homeId.toString()).resolve(response.id().toString()).resolve("v1.mp4");
        assertThat(Files.readAllBytes(stored)).containsExactly(1, 2, 3);
        verify(authorization).requireOwner(userId, homeId);
    }

    @Test
    void nonVideoUploadIsRejected() {
        var image = new MockMultipartFile("video", "face.png", "image/png", new byte[]{1});
        assertThatThrownBy(() -> FaceProfileServiceImpl.validateVideo(image))
                .isInstanceOf(AppException.class)
                .extracting(e -> ((AppException) e).getErrorCode())
                .isEqualTo(ErrorCode.FACE_SAMPLE_INVALID);
        // Some phones send video as application/octet-stream: the extension decides
        var octet = new MockMultipartFile("video", "face.MOV", "application/octet-stream", new byte[]{1});
        assertThat(FaceProfileServiceImpl.validateVideo(octet)).isEqualTo("mov");
    }

    @Test
    void trainingReportForAnOlderVideoIsIgnored() {
        HomeFaceProfile profile = trainedProfile();
        profile.setStatus(FaceProfileStatus.PENDING_TRAINING);
        profile.setSampleVersion(3);
        when(repository.findByIdAndHomeId(profile.getId(), homeId)).thenReturn(Optional.of(profile));

        service.reportTraining(userId, homeId, profile.getId(),
                new FaceTrainingReportRequest(2, FaceProfileStatus.TRAINED, 40, 0.9, "ok"));
        assertThat(profile.getStatus()).isEqualTo(FaceProfileStatus.PENDING_TRAINING);

        service.reportTraining(userId, homeId, profile.getId(),
                new FaceTrainingReportRequest(3, FaceProfileStatus.TRAINED, 40, 0.9, "ok"));
        assertThat(profile.getStatus()).isEqualTo(FaceProfileStatus.TRAINED);
        assertThat(profile.getTrainedVersion()).isEqualTo(3);
        assertThat(profile.getTrainedAt()).isNotNull();
    }

    @Test
    void recognizedPersonOpensTheirDoorOncePerCooldown() {
        HomeFaceProfile profile = trainedProfile();
        when(repository.findByIdAndHomeId(profile.getId(), homeId)).thenReturn(Optional.of(profile));
        var report = new FaceRecognitionReportRequest(profile.getId(), 0.82, null, "cam-1");

        FaceRecognitionResultResponse first = service.reportRecognition(userId, homeId, report);
        FaceRecognitionResultResponse second = service.reportRecognition(userId, homeId, report);

        assertThat(first.unlocked()).isTrue();
        assertThat(first.result()).isEqualTo(BiometricAccessLog.UNLOCKED);
        assertThat(second.result()).isEqualTo("COOLDOWN");
        @SuppressWarnings("unchecked")
        ArgumentCaptor<Map<String, Object>> params = ArgumentCaptor.forClass(Map.class);
        verify(commands, times(1)).sendCommand(eq(doorId), eq("OPEN"), params.capture(), eq(StateChangeSource.BIOMETRIC));
        assertThat(params.getValue()).containsEntry("autoCloseSeconds", 5);
        assertThat(profile.getLastSeenAt()).isNotNull();
    }

    @Test
    void strangerIsLoggedButNothingOpens() {
        FaceRecognitionResultResponse result = service.reportRecognition(userId, homeId,
                new FaceRecognitionReportRequest(null, 0.2, null, null));

        assertThat(result.result()).isEqualTo(BiometricAccessLog.UNKNOWN_PERSON);
        assertThat(result.unlocked()).isFalse();
        ArgumentCaptor<BiometricAccessLog> logged = ArgumentCaptor.forClass(BiometricAccessLog.class);
        verify(support).record(logged.capture());
        assertThat(logged.getValue().getResult()).isEqualTo(BiometricAccessLog.UNKNOWN_PERSON);
        verify(commands, times(0)).sendCommand(any(), any(), anyMap(), any());
    }
}
