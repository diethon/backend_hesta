package com.hesta.backend.service.impl;

import com.hesta.backend.dto.command.CommandResult;
import com.hesta.backend.dto.request.FaceProfileUpdateRequest;
import com.hesta.backend.dto.request.FaceRecognitionReportRequest;
import com.hesta.backend.dto.request.FaceTrainingReportRequest;
import com.hesta.backend.dto.response.BiometricMemberResponse;
import com.hesta.backend.dto.response.FaceProfileResponse;
import com.hesta.backend.dto.response.FaceRecognitionResultResponse;
import com.hesta.backend.entity.BiometricAccessLog;
import com.hesta.backend.entity.Device;
import com.hesta.backend.entity.HomeFaceProfile;
import com.hesta.backend.enums.BiometricMethod;
import com.hesta.backend.enums.FaceProfileStatus;
import com.hesta.backend.enums.StateChangeSource;
import com.hesta.backend.exception.AppException;
import com.hesta.backend.exception.ErrorCode;
import com.hesta.backend.repository.HomeFaceProfileRepository;
import com.hesta.backend.service.DeviceCommandService;
import com.hesta.backend.service.FaceProfileService;
import com.hesta.backend.service.HomeAuthorizationService;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.core.io.FileSystemResource;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.multipart.MultipartFile;

import java.io.IOException;
import java.io.InputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.nio.file.StandardCopyOption;
import java.time.Duration;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.TimeUnit;
import java.util.stream.Stream;

@Slf4j
@Service
@RequiredArgsConstructor
public class FaceProfileServiceImpl implements FaceProfileService {
    static final Set<String> VIDEO_EXTENSIONS = Set.of("mp4", "mov", "m4v", "3gp", "webm", "mkv", "avi");
    static final long MAX_VIDEO_BYTES = 20L * 1024 * 1024;

    private final HomeAuthorizationService authorizationService;
    private final HomeFaceProfileRepository profileRepository;
    private final DeviceCommandService deviceCommandService;
    private final BiometricHomeSupport support;

    @Value("${hesta.biometrics.storage-dir:uploads/biometrics}")
    private String storageDir = "uploads/biometrics";

    @Value("${hesta.biometrics.face.unlock-auto-close-seconds:5}")
    private int unlockAutoCloseSeconds = 5;

    /** The same person does not re-open the door within this window (they are still standing at it). */
    @Value("${hesta.biometrics.face.unlock-cooldown-seconds:15}")
    private long unlockCooldownSeconds = 15;

    /** Sightings without unlock (stranger, unlock disabled) are logged at most once per window. */
    @Value("${hesta.biometrics.face.sighting-log-seconds:60}")
    private long sightingLogSeconds = 60;

    @Value("${hesta.biometrics.command-wait-seconds:10}")
    private long commandWaitSeconds = 10;

    private final Map<String, Instant> lastAction = new ConcurrentHashMap<>();

    // ------------------------------------------------------------------ profiles

    @Override
    @Transactional(readOnly = true)
    public List<FaceProfileResponse> list(UUID userId, UUID homeId) {
        authorizationService.requireAccess(userId, homeId);
        return toResponses(homeId, profileRepository.findByHomeIdOrderByCreatedAtAsc(homeId));
    }

    @Override
    @Transactional
    public FaceProfileResponse create(UUID userId, UUID homeId, String displayName, UUID memberUserId,
                                      UUID doorDeviceId, boolean unlockEnabled, MultipartFile video) {
        authorizationService.requireOwner(userId, homeId);
        String name = requireName(displayName);
        UUID member = support.requireMemberOrNull(homeId, memberUserId);
        UUID door = doorDeviceId == null ? null : support.requireDoor(homeId, doorDeviceId).getId();
        String extension = validateVideo(video);

        HomeFaceProfile profile = profileRepository.save(HomeFaceProfile.builder()
                .homeId(homeId)
                .userId(member)
                .displayName(name)
                .status(FaceProfileStatus.PENDING_TRAINING)
                .unlockEnabled(unlockEnabled)
                .doorDeviceId(door)
                .sampleVersion(1)
                .trainedVersion(0)
                .trainingMessage("Đang chờ AI học khuôn mặt")
                .createdBy(userId)
                .build());
        storeSample(profile, video, extension);
        return toResponses(homeId, List.of(profileRepository.save(profile))).get(0);
    }

    @Override
    @Transactional
    public FaceProfileResponse replaceSample(UUID userId, UUID homeId, UUID profileId, MultipartFile video) {
        authorizationService.requireOwner(userId, homeId);
        HomeFaceProfile profile = load(homeId, profileId);
        String extension = validateVideo(video);
        Path previous = profile.getSamplePath() != null ? Paths.get(profile.getSamplePath()) : null;

        profile.setSampleVersion(profile.getSampleVersion() + 1);
        profile.setStatus(FaceProfileStatus.PENDING_TRAINING);
        profile.setTrainingMessage("Đang chờ AI học lại khuôn mặt");
        profile.setSamplesUsed(null);
        profile.setQualityScore(null);
        storeSample(profile, video, extension);
        if (previous != null && !previous.equals(Paths.get(profile.getSamplePath()))) {
            deleteQuietly(previous);
        }
        return toResponses(homeId, List.of(profileRepository.save(profile))).get(0);
    }

    @Override
    @Transactional
    public FaceProfileResponse update(UUID userId, UUID homeId, UUID profileId, FaceProfileUpdateRequest request) {
        authorizationService.requireOwner(userId, homeId);
        HomeFaceProfile profile = load(homeId, profileId);
        profile.setDisplayName(requireName(request.displayName()));
        profile.setUserId(support.requireMemberOrNull(homeId, request.userId()));
        profile.setUnlockEnabled(request.unlockEnabled());
        profile.setDoorDeviceId(request.doorDeviceId() == null ? null
                : support.requireDoor(homeId, request.doorDeviceId()).getId());
        return toResponses(homeId, List.of(profileRepository.save(profile))).get(0);
    }

    @Override
    @Transactional
    public void delete(UUID userId, UUID homeId, UUID profileId) {
        authorizationService.requireOwner(userId, homeId);
        HomeFaceProfile profile = load(homeId, profileId);
        profileRepository.delete(profile);
        deleteProfileDirectory(homeId, profileId);
    }

    @Override
    @Transactional(readOnly = true)
    public FaceSample loadSample(UUID userId, UUID homeId, UUID profileId) {
        authorizationService.requireOwner(userId, homeId);
        HomeFaceProfile profile = load(homeId, profileId);
        if (profile.getSamplePath() == null || !Files.isRegularFile(Paths.get(profile.getSamplePath()))) {
            throw new AppException(ErrorCode.FACE_SAMPLE_MISSING);
        }
        Path file = Paths.get(profile.getSamplePath());
        return new FaceSample(new FileSystemResource(file),
                profile.getSampleContentType() != null ? profile.getSampleContentType() : "video/mp4",
                file.getFileName().toString(), profile.getSampleVersion());
    }

    // ------------------------------------------------------------------ perception service

    @Override
    @Transactional
    public FaceProfileResponse reportTraining(UUID userId, UUID homeId, UUID profileId,
                                              FaceTrainingReportRequest request) {
        authorizationService.requireOwner(userId, homeId);
        HomeFaceProfile profile = load(homeId, profileId);
        if (!request.sampleVersion().equals(profile.getSampleVersion())) {
            // Trained an older video: a newer one was uploaded meanwhile and will be trained next
            return toResponses(homeId, List.of(profile)).get(0);
        }
        profile.setStatus(request.status());
        profile.setTrainingMessage(request.message());
        if (request.samplesUsed() != null) {
            profile.setSamplesUsed(request.samplesUsed());
        }
        if (request.qualityScore() != null) {
            profile.setQualityScore(request.qualityScore());
        }
        if (request.status() == FaceProfileStatus.TRAINED) {
            profile.setTrainedVersion(request.sampleVersion());
            profile.setTrainedAt(OffsetDateTime.now());
        }
        return toResponses(homeId, List.of(profileRepository.save(profile))).get(0);
    }

    @Override
    public FaceRecognitionResultResponse reportRecognition(UUID userId, UUID homeId,
                                                           FaceRecognitionReportRequest request) {
        authorizationService.requireOwner(userId, homeId);
        Double confidence = request.confidence();

        if (request.profileId() == null) {
            if (throttle("unknown:" + homeId, sightingLogSeconds)) {
                support.record(logEntry(homeId, null, null, BiometricAccessLog.UNKNOWN_PERSON, confidence,
                        "Phát hiện người lạ" + cameraNote(request)));
            }
            return new FaceRecognitionResultResponse(BiometricAccessLog.UNKNOWN_PERSON, false, null, null, null,
                    "Không nhận ra người này");
        }

        HomeFaceProfile profile = profileRepository.findByIdAndHomeId(request.profileId(), homeId)
                .orElseThrow(() -> new AppException(ErrorCode.FACE_PROFILE_NOT_FOUND));
        profile.setLastSeenAt(OffsetDateTime.now());
        profileRepository.save(profile);

        UUID door = profile.getDoorDeviceId();
        boolean wantUnlock = !Boolean.FALSE.equals(request.unlock()) && profile.isUnlockEnabled()
                && profile.getStatus() == FaceProfileStatus.TRAINED && door != null;
        if (!wantUnlock) {
            if (throttle("seen:" + profile.getId(), sightingLogSeconds)) {
                support.record(logEntry(homeId, profile, null, BiometricAccessLog.RECOGNIZED, confidence,
                        "Nhận diện khuôn mặt" + cameraNote(request)));
            }
            return new FaceRecognitionResultResponse(BiometricAccessLog.RECOGNIZED, false, profile.getId(),
                    profile.getDisplayName(), door, door == null
                    ? "Chưa chọn cửa để mở cho người này" : "Người này không được phép mở cửa bằng khuôn mặt");
        }
        Map<UUID, Device> doors = support.doors(homeId);
        if (!doors.containsKey(door)) {
            return new FaceRecognitionResultResponse(BiometricAccessLog.UNLOCK_FAILED, false, profile.getId(),
                    profile.getDisplayName(), door, "Cửa đã bị xóa khỏi nhà");
        }
        if (!throttle("unlock:" + profile.getId(), unlockCooldownSeconds)) {
            return new FaceRecognitionResultResponse("COOLDOWN", false, profile.getId(), profile.getDisplayName(),
                    door, "Vừa mở cửa cho người này");
        }

        CommandResult result = openDoor(door);
        boolean unlocked = result != null && result.isSuccess();
        String detail = unlocked ? "Mở cửa bằng khuôn mặt" + cameraNote(request)
                : "Không mở được cửa: " + (result != null && result.getMessage() != null ? result.getMessage()
                : "cửa không phản hồi");
        support.record(logEntry(homeId, profile, door,
                unlocked ? BiometricAccessLog.UNLOCKED : BiometricAccessLog.UNLOCK_FAILED, confidence, detail));
        if (!unlocked) {
            lastAction.remove("unlock:" + profile.getId()); // allow an immediate retry
        }
        return new FaceRecognitionResultResponse(unlocked ? BiometricAccessLog.UNLOCKED : BiometricAccessLog.UNLOCK_FAILED,
                unlocked, profile.getId(), profile.getDisplayName(), door, detail);
    }

    private CommandResult openDoor(UUID door) {
        Map<String, Object> params = new LinkedHashMap<>();
        if (unlockAutoCloseSeconds > 0) {
            params.put("autoCloseSeconds", unlockAutoCloseSeconds);
        }
        try {
            return deviceCommandService.sendCommand(door, "OPEN", params, StateChangeSource.BIOMETRIC)
                    .get(commandWaitSeconds, TimeUnit.SECONDS);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return null;
        } catch (Exception e) {
            log.warn("Face unlock: OPEN command to {} failed: {}", door, e.getMessage());
            return null;
        }
    }

    /** True (and remembers now) when [key] did not happen within [seconds]. */
    boolean throttle(String key, long seconds) {
        Instant now = Instant.now();
        Instant previous = lastAction.get(key);
        if (previous != null && Duration.between(previous, now).getSeconds() < seconds) {
            return false;
        }
        lastAction.put(key, now);
        return true;
    }

    private static String cameraNote(FaceRecognitionReportRequest request) {
        return request.cameraId() != null && !request.cameraId().isBlank() ? " (camera " + request.cameraId() + ")" : "";
    }

    private static BiometricAccessLog logEntry(UUID homeId, HomeFaceProfile profile, UUID door, String result,
                                               Double confidence, String detail) {
        return BiometricAccessLog.builder()
                .homeId(homeId)
                .deviceId(door)
                .method(BiometricMethod.FACE)
                .result(result)
                .faceProfileId(profile != null ? profile.getId() : null)
                .userId(profile != null ? profile.getUserId() : null)
                .personLabel(profile != null ? profile.getDisplayName() : null)
                .confidence(confidence)
                .detail(detail != null && detail.length() > 255 ? detail.substring(0, 255) : detail)
                .build();
    }

    // ------------------------------------------------------------------ storage

    static String validateVideo(MultipartFile video) {
        if (video == null || video.isEmpty() || video.getSize() > MAX_VIDEO_BYTES) {
            throw new AppException(ErrorCode.FACE_SAMPLE_INVALID);
        }
        String extension = extensionOf(video.getOriginalFilename());
        String contentType = video.getContentType() == null ? "" : video.getContentType().toLowerCase(Locale.ROOT);
        if (!VIDEO_EXTENSIONS.contains(extension) && !contentType.startsWith("video/")) {
            throw new AppException(ErrorCode.FACE_SAMPLE_INVALID);
        }
        return VIDEO_EXTENSIONS.contains(extension) ? extension : "mp4";
    }

    static String extensionOf(String fileName) {
        if (fileName == null) {
            return "";
        }
        int dot = fileName.lastIndexOf('.');
        return dot < 0 ? "" : fileName.substring(dot + 1).trim().toLowerCase(Locale.ROOT);
    }

    private void storeSample(HomeFaceProfile profile, MultipartFile video, String extension) {
        Path dir = profileDirectory(profile.getHomeId(), profile.getId());
        Path target = dir.resolve("v" + profile.getSampleVersion() + "." + extension).normalize();
        try (InputStream in = video.getInputStream()) {
            Files.createDirectories(dir);
            Files.copy(in, target, StandardCopyOption.REPLACE_EXISTING);
        } catch (IOException e) {
            log.error("Cannot store face video of profile {}", profile.getId(), e);
            throw new AppException(ErrorCode.FACE_SAMPLE_STORAGE_FAILED);
        }
        profile.setSamplePath(target.toString());
        profile.setSampleContentType(video.getContentType() != null && video.getContentType().startsWith("video/")
                ? video.getContentType() : "video/" + ("mov".equals(extension) ? "quicktime" : extension));
        profile.setSampleSizeBytes(video.getSize());
    }

    private Path profileDirectory(UUID homeId, UUID profileId) {
        Path base = Paths.get(storageDir).toAbsolutePath().normalize();
        return base.resolve(homeId.toString()).resolve(profileId.toString()).normalize();
    }

    private void deleteProfileDirectory(UUID homeId, UUID profileId) {
        Path dir = profileDirectory(homeId, profileId);
        if (!Files.isDirectory(dir)) {
            return;
        }
        try (Stream<Path> files = Files.walk(dir)) {
            files.sorted(Comparator.reverseOrder()).forEach(FaceProfileServiceImpl::deleteQuietly);
        } catch (IOException e) {
            log.warn("Cannot delete face data directory {}", dir, e);
        }
    }

    private static void deleteQuietly(Path path) {
        try {
            Files.deleteIfExists(path);
        } catch (IOException e) {
            log.warn("Cannot delete {}", path, e);
        }
    }

    // ------------------------------------------------------------------ helpers

    private static String requireName(String name) {
        if (name == null || name.isBlank()) {
            throw new AppException(ErrorCode.BIOMETRIC_NAME_REQUIRED);
        }
        String trimmed = name.trim();
        if (trimmed.length() > 100) {
            throw new AppException(ErrorCode.INVALID_REQUEST);
        }
        return trimmed;
    }

    private HomeFaceProfile load(UUID homeId, UUID profileId) {
        return profileRepository.findByIdAndHomeId(profileId, homeId)
                .orElseThrow(() -> new AppException(ErrorCode.FACE_PROFILE_NOT_FOUND));
    }

    private List<FaceProfileResponse> toResponses(UUID homeId, List<HomeFaceProfile> profiles) {
        Map<UUID, Device> doors = support.doors(homeId);
        Map<UUID, BiometricMemberResponse> members = support.members(homeId);
        List<FaceProfileResponse> out = new ArrayList<>(profiles.size());
        for (HomeFaceProfile p : profiles) {
            Device door = p.getDoorDeviceId() != null ? doors.get(p.getDoorDeviceId()) : null;
            BiometricMemberResponse member = p.getUserId() != null ? members.get(p.getUserId()) : null;
            out.add(new FaceProfileResponse(p.getId(), p.getUserId(), member != null ? member.fullName() : null,
                    p.getDisplayName(), p.getStatus(), p.isUnlockEnabled(), p.getDoorDeviceId(),
                    door != null ? door.getName() : null, p.getSamplePath() != null, p.getSampleSizeBytes(),
                    p.getSampleVersion(), p.getTrainedVersion(), p.getSamplesUsed(), p.getQualityScore(),
                    p.getTrainingMessage(), p.getTrainedAt(), p.getLastSeenAt(), p.getCreatedAt(), p.getUpdatedAt()));
        }
        return out;
    }
}
