package com.hesta.backend.service.impl;

import com.hesta.backend.dto.request.AdminCreateDeviceRequest;
import com.hesta.backend.dto.request.DeviceClaimRequest;
import com.hesta.backend.dto.response.AdminDeviceCreatedResponse;
import com.hesta.backend.dto.response.DevicePublicPreviewResponse;
import com.hesta.backend.dto.response.DeviceResponse;
import com.hesta.backend.dto.response.QrInfoResponse;
import com.hesta.backend.entity.*;
import com.hesta.backend.enums.DeviceStatus;
import com.hesta.backend.enums.EdgeNodeStatus;
import com.hesta.backend.exception.AppException;
import com.hesta.backend.exception.ErrorCode;
import com.hesta.backend.repository.DeviceRegistrationTokenRepository;
import com.hesta.backend.repository.DeviceRepository;
import com.hesta.backend.repository.EdgeNodeRepository;
import com.hesta.backend.repository.RoomRepository;
import com.hesta.backend.repository.UserRepository;
import com.hesta.backend.service.DeviceOnboardingService;
import com.hesta.backend.service.HomeAuthorizationService;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.security.SecureRandom;
import java.time.OffsetDateTime;
import java.util.*;

@Slf4j
@Service
@RequiredArgsConstructor
public class DeviceOnboardingServiceImpl implements DeviceOnboardingService {

    private final DeviceRepository deviceRepository;
    private final DeviceRegistrationTokenRepository tokenRepository;
    private final EdgeNodeRepository edgeNodeRepository;
    private final RoomRepository roomRepository;
    private final UserRepository userRepository;
    private final HomeAuthorizationService homeAuthorizationService;
    private final com.hesta.backend.repository.DeviceCatalogRepository catalogRepository;

    @org.springframework.beans.factory.annotation.Autowired(required = false)
    private com.hesta.backend.cache.HestaCacheService cacheService;

    private static final int TOKEN_EXPIRY_DAYS = 7;
    private static final String QR_SCHEME_PREFIX = "syna://device/register?token=";
    private static final SecureRandom SECURE_RANDOM = new SecureRandom();

    @Override
    @Transactional
    public AdminDeviceCreatedResponse adminCreateDevice(UUID adminId, AdminCreateDeviceRequest request) {
        log.info("Admin [{}] creating device with serial: [{}]", adminId, request.getSerialNumber());

        if (request.getSerialNumber() == null || request.getSerialNumber().trim().isEmpty()) {
            throw new AppException(ErrorCode.SERIAL_NUMBER_REQUIRED);
        }
        if (request.getDeviceType() == null || request.getDeviceType().trim().isEmpty()) {
            throw new AppException(ErrorCode.DEVICE_TYPE_REQUIRED);
        }

        String serialNumber = request.getSerialNumber().trim();
        if (deviceRepository.existsBySerialNumberIncludingDeleted(serialNumber)) {
            throw new AppException(ErrorCode.DEVICE_SERIAL_EXISTS);
        }

        // Tên sản phẩm: Admin không bắt buộc đặt tên, dùng tên mặc định theo loại thiết bị để người dùng tự đặt sau
        String deviceName = (request.getName() != null && !request.getName().trim().isEmpty())
                ? request.getName().trim()
                : request.getDeviceType().trim().toUpperCase();

        // Mã Node: Lấy từ request nếu có, hoặc tự động tạo theo số serial
        String nodeCode = (request.getNodeCode() != null && !request.getNodeCode().trim().isEmpty())
                ? request.getNodeCode().trim()
                : "node-" + serialNumber.toLowerCase().replaceAll("[^a-z0-9_-]", "");

        // 1. Tạo hoặc liên kết EdgeNode (để trống home_id, chưa gán vào nhà/phòng nào)
        EdgeNode edgeNode = edgeNodeRepository.findByNodeCode(nodeCode)
                .orElseGet(() -> {
                    EdgeNode newNode = EdgeNode.builder()
                            .nodeCode(nodeCode)
                            // Node chưa từng kết nối MQTT -> OFFLINE cho tới khi thiết bị thật online
                            .status(EdgeNodeStatus.OFFLINE)
                            .home(null) // Để trống nhà/phòng
                            .build();
                    return edgeNodeRepository.save(newNode);
                });

        User admin = adminId != null ? userRepository.findById(adminId).orElse(null) : null;
        com.hesta.backend.entity.DeviceCatalog catalog = null;
        if (catalogRepository != null) {
            if (request.getCatalogId() != null) {
                catalog = catalogRepository.findById(request.getCatalogId()).orElse(null);
            } else if (request.getModel() != null && !request.getModel().trim().isEmpty()) {
                catalog = catalogRepository.findByModelCode(request.getModel().trim()).orElse(null);
            }
        }

        String imageUrl = request.getImageUrl();
        if ((imageUrl == null || imageUrl.trim().isEmpty()) && catalog != null) {
            imageUrl = catalog.getImageUrl();
        }

        String localId = request.getLocalId() != null && !request.getLocalId().trim().isEmpty()
                ? request.getLocalId().trim()
                : "dev-" + serialNumber.toLowerCase(Locale.ROOT).replaceAll("[^a-z0-9_-]", "");

        if (edgeNode.getId() != null
                && deviceRepository.existsByNodeIdAndLocalIdIncludingDeleted(edgeNode.getId(), localId)) {
            throw new AppException(ErrorCode.DEVICE_SERIAL_EXISTS);
        }

        // 2. Tạo Device: Đã có node_id (liên kết với edgeNode), room_id để trống (null)
        Device device = Device.builder()
                .name(deviceName)
                .deviceType(request.getDeviceType().trim().toUpperCase())
                .model(request.getModel() != null ? request.getModel().trim() : (catalog != null ? catalog.getModelCode() : null))
                .serialNumber(serialNumber)
                .localId(localId)
                .status(DeviceStatus.UNCLAIMED)
                .node(edgeNode) // <-- GẮN NODE_ID VÀO DEVICE!
                .room(null)     // <-- ĐỂ TRỐNG PHÒNG!
                .currentState(new HashMap<>(Map.of("power", "OFF")))
                .icon(request.getIcon() != null ? request.getIcon().trim() : (catalog != null ? catalog.getIcon() : null))
                .imageUrl(imageUrl != null ? imageUrl.trim() : null)
                .catalog(catalog)
                .capabilities(request.getCapabilities() != null
                        ? new DeviceCapabilities(request.getCapabilities())
                        : (catalog != null && catalog.getDefaultCapabilities() != null ? catalog.getDefaultCapabilities() : new DeviceCapabilities()))
                .build();

        Device savedDevice = deviceRepository.save(device);

        // Generate QR token
        QrTokenBundle bundle = createTokenBundle(savedDevice, admin);
        tokenRepository.save(bundle.tokenEntity);

        QrInfoResponse qrResponse = QrInfoResponse.builder()
                .payload(QR_SCHEME_PREFIX + bundle.rawToken)
                .token(bundle.rawToken)
                .expiresAt(bundle.tokenEntity.getExpiresAt())
                .singleUse(true)
                .build();

        return AdminDeviceCreatedResponse.builder()
                .device(DeviceResponse.fromEntity(savedDevice))
                .qr(qrResponse)
                .build();
    }

    @Override
    @Transactional(readOnly = true)
    public DeviceResponse getDeviceById(UUID deviceId) {
        Device device = deviceRepository.findById(deviceId)
                .orElseThrow(() -> new AppException(ErrorCode.DEVICE_NOT_FOUND));
        return DeviceResponse.fromEntity(device);
    }

    @Override
    @Transactional
    public QrInfoResponse getDeviceQr(UUID deviceId) {
        Device device = deviceRepository.findById(deviceId)
                .orElseThrow(() -> new AppException(ErrorCode.DEVICE_NOT_FOUND));

        List<DeviceRegistrationToken> activeTokens = tokenRepository.findActiveTokensByDeviceId(deviceId);
        DeviceRegistrationToken tokenEntity = activeTokens.stream()
                .filter(DeviceRegistrationToken::isValid)
                .findFirst()
                .orElse(null);

        if (tokenEntity == null) {
            // Generate a fresh one if none exists or all expired
            QrTokenBundle bundle = createTokenBundle(device, null);
            tokenRepository.save(bundle.tokenEntity);
            return QrInfoResponse.builder()
                    .payload(QR_SCHEME_PREFIX + bundle.rawToken)
                    .token(bundle.rawToken)
                    .expiresAt(bundle.tokenEntity.getExpiresAt())
                    .singleUse(true)
                    .build();
        }

        // Return info for the active token (re-encoded or regeneration recommended if raw token wasn't preserved)
        // Since token is hashed in DB, if needed generate fresh to ensure full plaintext token available
        QrTokenBundle bundle = createTokenBundle(device, null);
        tokenRepository.save(bundle.tokenEntity);
        return QrInfoResponse.builder()
                .payload(QR_SCHEME_PREFIX + bundle.rawToken)
                .token(bundle.rawToken)
                .expiresAt(bundle.tokenEntity.getExpiresAt())
                .singleUse(true)
                .build();
    }

    @Override
    @Transactional
    public QrInfoResponse regenerateQr(UUID adminId, UUID deviceId) {
        log.info("Admin [{}] regenerating QR for device [{}]", adminId, deviceId);
        Device device = deviceRepository.findById(deviceId)
                .orElseThrow(() -> new AppException(ErrorCode.DEVICE_NOT_FOUND));

        User admin = adminId != null ? userRepository.findById(adminId).orElse(null) : null;

        // Invalidate all existing tokens for this device
        List<DeviceRegistrationToken> existingTokens = tokenRepository.findActiveTokensByDeviceId(deviceId);
        OffsetDateTime now = OffsetDateTime.now();
        for (DeviceRegistrationToken t : existingTokens) {
            t.setRevokedAt(now);
        }
        tokenRepository.saveAll(existingTokens);

        // Generate new token
        QrTokenBundle bundle = createTokenBundle(device, admin);
        tokenRepository.save(bundle.tokenEntity);

        return QrInfoResponse.builder()
                .payload(QR_SCHEME_PREFIX + bundle.rawToken)
                .token(bundle.rawToken)
                .expiresAt(bundle.tokenEntity.getExpiresAt())
                .singleUse(true)
                .build();
    }

    @Override
    @Transactional(readOnly = true)
    public DevicePublicPreviewResponse resolveQrToken(String rawToken) {
        if (rawToken == null || rawToken.trim().isEmpty()) {
            throw new AppException(ErrorCode.QR_TOKEN_INVALID);
        }

        String hash = hashToken(rawToken.trim());
        DeviceRegistrationToken token = tokenRepository.findByTokenHashWithDevice(hash)
                .orElseThrow(() -> new AppException(ErrorCode.QR_TOKEN_INVALID));

        if (token.isRevoked()) {
            throw new AppException(ErrorCode.QR_TOKEN_INVALID);
        }
        if (token.isUsed()) {
            throw new AppException(ErrorCode.QR_TOKEN_USED);
        }
        if (token.isExpired()) {
            throw new AppException(ErrorCode.QR_TOKEN_EXPIRED);
        }

        Device device = token.getDevice();
        if (device == null) {
            throw new AppException(ErrorCode.DEVICE_NOT_FOUND);
        }
        if (isClaimed(device)) {
            throw new AppException(ErrorCode.DEVICE_ALREADY_CLAIMED);
        }

        return DevicePublicPreviewResponse.builder()
                .deviceId(device.getId())
                .name(device.getName())
                .deviceType(device.getDeviceType())
                .model(device.getModel())
                .serialNumber(device.getSerialNumber())
                .status(DeviceStatus.UNCLAIMED.name())
                .nodeCode(device.getNode() != null ? device.getNode().getNodeCode() : null)
                .nodeId(device.getNode() != null ? device.getNode().getId() : null)
                .build();
    }

    @Override
    @Transactional
    public DeviceResponse claimDevice(UUID userId, UUID deviceId, DeviceClaimRequest request) {
        log.info("User [{}] claiming device [{}] into home [{}] room [{}]",
                userId, deviceId, request.getHomeId(), request.getRoomId());

        if (request.getToken() == null || request.getToken().trim().isEmpty()) {
            throw new AppException(ErrorCode.QR_TOKEN_INVALID);
        }

        String hash = hashToken(request.getToken().trim());
        DeviceRegistrationToken token = tokenRepository.findByTokenHashWithDevice(hash)
                .orElseThrow(() -> new AppException(ErrorCode.QR_TOKEN_INVALID));

        if (!token.getDevice().getId().equals(deviceId)) {
            throw new AppException(ErrorCode.QR_TOKEN_INVALID);
        }
        if (token.isRevoked()) {
            throw new AppException(ErrorCode.QR_TOKEN_INVALID);
        }
        if (token.isUsed()) {
            throw new AppException(ErrorCode.QR_TOKEN_USED);
        }
        if (token.isExpired()) {
            throw new AppException(ErrorCode.QR_TOKEN_EXPIRED);
        }

        Device device = token.getDevice();
        if (isClaimed(device)) {
            throw new AppException(ErrorCode.DEVICE_ALREADY_CLAIMED);
        }

        // Authorize user access to Home
        Home home = homeAuthorizationService.requireAccess(userId, request.getHomeId());

        // Validate Room belongs to Home & user has access
        Room room = roomRepository.findById(request.getRoomId())
                .orElseThrow(() -> new AppException(ErrorCode.ROOM_NOT_FOUND));
        if (room.getHome() == null || !room.getHome().getId().equals(home.getId())) {
            throw new AppException(ErrorCode.ROOM_NOT_FOUND);
        }
        if (!roomRepository.hasAccessToRoom(room.getId(), userId)) {
            throw new AppException(ErrorCode.ROOM_ACCESS_DENIED);
        }

        // 1. Gán EdgeNode vào Home của người dùng (khi Admin tạo đã có node, giờ gán home_id)
        EdgeNode edgeNode = device.getNode();
        if (edgeNode == null) {
            String nodeCode = (request.getNodeCode() != null && !request.getNodeCode().trim().isEmpty())
                    ? request.getNodeCode().trim()
                    : "node-" + device.getSerialNumber().toLowerCase().replaceAll("[^a-z0-9_-]", "");
            edgeNode = edgeNodeRepository.findByHomeIdAndNodeCode(home.getId(), nodeCode)
                    .orElseGet(() -> edgeNodeRepository.findByNodeCode(nodeCode)
                            .orElseGet(() -> EdgeNode.builder()
                                    .nodeCode(nodeCode)
                                    .status(EdgeNodeStatus.ONLINE)
                                    .build()));
        }
        // Device đã có node riêng do admin tạo kèm QR -> giữ nguyên node_code, không đổi theo request.
        // (App cũ gửi cứng "esp32-001" làm mọi node trong một nhà trùng node_code -> vi phạm unique.)

        edgeNode.setHome(home);
        edgeNode.setStatus(EdgeNodeStatus.ONLINE);
        edgeNode = edgeNodeRepository.save(edgeNode);
        device.setNode(edgeNode);

        // 2. Gán tên sản phẩm do người dùng đặt lúc onboarding
        if (request.getName() != null && !request.getName().trim().isEmpty()) {
            device.setName(request.getName().trim());
        }

        // 3. Gán phòng cho Device và chuyển trạng thái sang ONLINE
        device.setRoom(room);
        device.setStatus(DeviceStatus.ONLINE);

        // Generate MQTT topic if needed
        String nodeCodeStr = device.getNode() != null ? device.getNode().getNodeCode() : "default";
        String localIdStr = device.getLocalId() != null ? device.getLocalId() : device.getId().toString();
        device.setMqttTopic(String.format("hesta/nodes/%s/devices/%s/state", nodeCodeStr, localIdStr));

        // Mark token as used
        token.setUsedAt(OffsetDateTime.now());
        tokenRepository.save(token);

        Device saved = deviceRepository.save(device);
        if (cacheService != null && home != null && home.getId() != null) {
            String prefix = home.getId() + ":";
            cacheService.evictByPrefix("devices:home", prefix);
            cacheService.evictByPrefix("rooms:home", prefix);
        }
        log.info("Device [{}] claimed successfully as [{}] in room [{}]", saved.getId(), saved.getName(), room.getName());
        return DeviceResponse.fromEntity(saved);
    }

    /**
     * Thiết bị chỉ được coi là đã thêm vào nhà khi đã có phòng (claim luôn gán phòng).
     * Không dựa riêng vào status vì watchdog MQTT có thể đã đổi UNCLAIMED -> OFFLINE/ONLINE
     * cho thiết bị mới tạo (dữ liệu cũ trước bản sửa này).
     */
    private static boolean isClaimed(Device device) {
        return device.getStatus() != DeviceStatus.UNCLAIMED && device.getRoom() != null;
    }

    private QrTokenBundle createTokenBundle(Device device, User admin) {
        byte[] randomBytes = new byte[32];
        SECURE_RANDOM.nextBytes(randomBytes);
        String rawToken = HexFormat.of().formatHex(randomBytes);
        String tokenHash = hashToken(rawToken);

        DeviceRegistrationToken tokenEntity = DeviceRegistrationToken.builder()
                .device(device)
                .tokenHash(tokenHash)
                .expiresAt(OffsetDateTime.now().plusDays(TOKEN_EXPIRY_DAYS))
                .createdBy(admin)
                .build();

        return new QrTokenBundle(rawToken, tokenEntity);
    }

    private static String hashToken(String token) {
        try {
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            byte[] hashBytes = digest.digest(token.getBytes(StandardCharsets.UTF_8));
            return HexFormat.of().formatHex(hashBytes);
        } catch (NoSuchAlgorithmException e) {
            throw new RuntimeException("SHA-256 algorithm not available", e);
        }
    }

    private record QrTokenBundle(String rawToken, DeviceRegistrationToken tokenEntity) {}
}
