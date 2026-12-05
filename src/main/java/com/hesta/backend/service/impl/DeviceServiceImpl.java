package com.hesta.backend.service.impl;



import com.fasterxml.jackson.core.type.TypeReference;
import com.hesta.backend.cache.HestaCacheService;
import com.hesta.backend.dto.command.DeviceStateChangedEvent;

import com.hesta.backend.dto.request.DeviceUpdateRequest;

import com.hesta.backend.dto.response.DeviceResponse;
import com.hesta.backend.energy.EnergyPowerCalculator;

import com.hesta.backend.entity.Device;

import com.hesta.backend.entity.Room;

import com.hesta.backend.repository.DeviceRepository;

import com.hesta.backend.repository.DeviceStateHistoryRepository;

import com.hesta.backend.repository.RoomRepository;

import com.hesta.backend.service.DeviceService;

import com.hesta.backend.realtime.publisher.RealtimeEventPublisher;

import com.hesta.backend.realtime.model.RealtimeEvent;

import com.hesta.backend.realtime.model.RealtimeEventType;

import com.hesta.backend.enums.StateChangeSource;

import com.hesta.backend.entity.DeviceStateHistory;

import com.hesta.backend.service.HomeAuthorizationService;
import com.hesta.backend.service.MemberAccessContext;
import com.hesta.backend.enums.AccessLevel;
import com.hesta.backend.enums.AccessScope;
import com.hesta.backend.mapper.TwinSnapshotMapper;

import lombok.RequiredArgsConstructor;

import com.hesta.backend.exception.AppException;

import com.hesta.backend.exception.ErrorCode;

import org.springframework.context.ApplicationEventPublisher;

import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Isolation;
import org.springframework.transaction.annotation.Transactional;



import java.util.ArrayList;

import java.util.List;

import java.util.Collections;

import java.util.Map;

import java.util.HashMap;

import java.util.Set;

import java.util.UUID;

import java.util.concurrent.ConcurrentHashMap;

import java.time.OffsetDateTime;

import java.time.Duration;

import java.util.stream.Collectors;



@Service

@RequiredArgsConstructor

public class DeviceServiceImpl implements DeviceService {

    /**
     * Diagnostic / identity fields that firmware attaches to every telemetry packet.
     * They change on every packet (uptime, rssi, heap) or merely repeat the topic identity,
     * so they must never be treated as device state: otherwise every heartbeat looks like a
     * "state change" and writes a device_state_history row + WebSocket event + cache eviction.
     */
    static final Set<String> NON_STATE_KEYS = Set.of(
            "source", "uptime", "rssi", "heap", "freeHeap", "free_heap",
            "nodeId", "deviceId", "deviceType", "device");

    static Map<String, Object> stripNonStateKeys(Map<String, Object> state) {
        Map<String, Object> cleaned = new HashMap<>(state);
        cleaned.keySet().removeAll(NON_STATE_KEYS);
        return cleaned;
    }



    private final DeviceRepository deviceRepository;

    private final HomeAuthorizationService homeAuthorizationService;

    private final RoomRepository roomRepository;

    private final DeviceStateHistoryRepository deviceStateHistoryRepository;

    private final ApplicationEventPublisher applicationEventPublisher;

    private final TwinSnapshotMapper twinSnapshotMapper;
    private final com.hesta.backend.service.automation.DeviceReferenceCleaner deviceReferenceCleaner;
    private final com.hesta.backend.repository.UserFavoriteDeviceRepository userFavoriteDeviceRepository;
    @org.springframework.beans.factory.annotation.Autowired(required = false)

    private com.hesta.backend.service.ManualOverrideService manualOverrideService;
    @org.springframework.beans.factory.annotation.Autowired(required = false)

    private com.hesta.backend.service.DeviceHealthService deviceHealthService;
    @org.springframework.beans.factory.annotation.Autowired(required = false)
    private com.hesta.backend.service.EnergyAnalyticsService energyAnalyticsService;
    @org.springframework.beans.factory.annotation.Autowired(required = false)
    private com.hesta.backend.repository.EdgeNodeRepository edgeNodeRepository;
    @org.springframework.beans.factory.annotation.Autowired(required = false)
    private HestaCacheService cacheService;

    void setCacheService(HestaCacheService cacheService) {
        this.cacheService = cacheService;
    }

    private static final String HOME_DEVICES_NAMESPACE = "devices:home";
    private static final String HOME_ACTIVITY_NAMESPACE = "home:activity";
    private static final String ROOMS_HOME_NAMESPACE = "rooms:home";
    private static final Duration HOME_DEVICES_CACHE_TTL = Duration.ofSeconds(20);
    private static final Duration HOME_ACTIVITY_CACHE_TTL = Duration.ofSeconds(15);

    private static final String HISTORY_CACHE_NAMESPACE = "device:history";
    private static final long HISTORY_CACHE_TTL_MILLIS = 15_000L;
    private final Map<UUID, CacheEntry<List<com.hesta.backend.dto.response.DeviceStateHistoryResponse>>> historyCache = new ConcurrentHashMap<>();

    private record CacheEntry<T>(T value, long expiresAt) {
        boolean isExpired() {
            return System.currentTimeMillis() > expiresAt;
        }
    }

    private static final ConcurrentHashMap<UUID, OffsetDateTime> lastSensorSaveTime = new ConcurrentHashMap<>();
    /** A state report this soon after one of our commands is the command's echo, not a wall switch. */
    private static final long PHYSICAL_SWITCH_GRACE_MS = 15_000;
    @org.springframework.beans.factory.annotation.Autowired(required = false)
    private com.hesta.backend.service.BehaviorEventRecorder behaviorEventRecorder;
    @org.springframework.beans.factory.annotation.Autowired(required = false)
    private com.hesta.backend.repository.SensorReadingRepository sensorReadingRepository;

    private void checkHomeAccess(UUID userId, UUID homeId) {

        homeAuthorizationService.requireAccess(userId, homeId);

    }



    private void checkHomeOwner(UUID userId, UUID homeId) {

        homeAuthorizationService.requireSceneManagement(userId, homeId);

    }



    private DeviceResponse mapWithOverride(Device device) {

        DeviceResponse res = DeviceResponse.fromEntity(device);

        if (res != null && manualOverrideService != null) {

            OffsetDateTime overrideUntil = manualOverrideService.getOverrideUntil(device.getId());

            res.setManualOverrideUntil(overrideUntil);

            res.setManualOverrideActive(overrideUntil != null);

        }

        return res;

    }



    @Override

    @Transactional(readOnly = true)

    public List<DeviceResponse> getDevicesByHome(UUID userId, UUID homeId) {

        checkHomeAccess(userId, homeId);
        MemberAccessContext ctx = homeAuthorizationService.loadAccessContext(homeId, userId);
        String scopeKey = (ctx == null || ctx.isOwner() || ctx.scope() != AccessScope.CUSTOM)
                ? "ALL"
                : ("USER:" + (userId != null ? userId.toString() : "anon"));
        String cacheKey = homeId + ":" + scopeKey;

        if (cacheService != null && cacheService.isReadThroughCacheEnabled()) {
            java.util.Optional<List<DeviceResponse>> cached = cacheService.get(
                    HOME_DEVICES_NAMESPACE,
                    cacheKey,
                    new TypeReference<List<DeviceResponse>>() {}
            );
            if (cached.isPresent()) {
                return withUserFavorites(userId, cached.get());
            }
        }

        List<Device> deviceList = deviceRepository.findByHomeIdWithRoomAndNode(homeId);

        if (deviceList.isEmpty()) {
            if (cacheService != null && cacheService.isReadThroughCacheEnabled()) {
                cacheService.put(HOME_DEVICES_NAMESPACE, cacheKey, Collections.emptyList(), HOME_DEVICES_CACHE_TTL);
            }
            return Collections.emptyList();
        }

        List<Device> visibleDevices = deviceList.stream()
                .filter(d -> !d.isDeleted())
                .filter(d -> {
                    if (ctx != null && !ctx.isOwner() && ctx.scope() == AccessScope.CUSTOM) {
                        AccessLevel level = homeAuthorizationService.effectiveLevel(ctx, d);
                        return level != null && level.canView();
                    }
                    return true;
                })
                .collect(Collectors.toList());

        if (visibleDevices.isEmpty()) {
            if (cacheService != null && cacheService.isReadThroughCacheEnabled()) {
                cacheService.put(HOME_DEVICES_NAMESPACE, cacheKey, Collections.emptyList(), HOME_DEVICES_CACHE_TTL);
            }
            return Collections.emptyList();

        }

        List<UUID> deviceIds = visibleDevices.stream().map(Device::getId).collect(Collectors.toList());
        Map<UUID, OffsetDateTime> overrides = (manualOverrideService != null)

                ? manualOverrideService.getOverridesUntil(deviceIds)

                : Collections.emptyMap();
        List<DeviceResponse> responses = visibleDevices.stream().map(device -> {
            DeviceResponse res = DeviceResponse.fromEntity(device);

            if (res != null) {

                OffsetDateTime until = overrides.get(device.getId());

                res.setManualOverrideUntil(until);

                res.setManualOverrideActive(until != null);
                AccessLevel level = (ctx != null) ? homeAuthorizationService.effectiveLevel(ctx, device) : null;
                res.setAccessLevel(level != null ? level : AccessLevel.CONTROL);
            }

            return res;

        }).collect(Collectors.toList());

        hydrateLatestSensorReadings(responses);
        if (cacheService != null && cacheService.isReadThroughCacheEnabled()) {
            cacheService.put(HOME_DEVICES_NAMESPACE, cacheKey, responses, HOME_DEVICES_CACHE_TTL);
        }
        return withUserFavorites(userId, responses);

    }



    @Override

    @Transactional(readOnly = true)

    public List<DeviceResponse> getDevicesByRoom(UUID userId, UUID roomId) {

        Room room = roomRepository.findById(roomId)

                .orElseThrow(() -> new AppException(ErrorCode.ROOM_NOT_FOUND));
        UUID homeId = room.getHome().getId();
        checkHomeAccess(userId, homeId);
        MemberAccessContext ctx = homeAuthorizationService.loadAccessContext(homeId, userId);
        Set<UUID> favorites = favoriteDeviceIds(userId);

        List<DeviceResponse> responses = deviceRepository.findByRoomId(roomId).stream()
                .filter(d -> !d.isDeleted())
                .filter(d -> {
                    if (ctx != null && !ctx.isOwner() && ctx.scope() == AccessScope.CUSTOM) {
                        AccessLevel level = homeAuthorizationService.effectiveLevel(ctx, d);
                        return level != null && level.canView();
                    }
                    return true;
                })
                .map(d -> {
                    DeviceResponse res = mapWithOverride(d);
                    if (res != null) {
                        AccessLevel level = (ctx != null) ? homeAuthorizationService.effectiveLevel(ctx, d) : null;
                        res.setAccessLevel(level != null ? level : AccessLevel.CONTROL);
                        res.setIsFavorite(favorites.contains(d.getId()));
                    }
                    return res;
                })
                .collect(Collectors.toList());

        hydrateLatestSensorReadings(responses);
        return responses;

    }



    private UUID getHomeId(Device device) {

        if (device.getHome() != null) {

            return device.getHome().getId();

        }

        throw new AppException(ErrorCode.DEVICE_NOT_FOUND);

    }



    private boolean isPowerOn(Object val) {

        if (val == null) return false;

        if (val instanceof Boolean b) return b;

        if (val instanceof Number n) return n.intValue() == 1;

        String s = val.toString().trim().toUpperCase();

        return "ON".equals(s) || "TRUE".equals(s) || "1".equals(s);

    }



    @Override

    @Transactional(readOnly = true)

    public DeviceResponse getDeviceDetail(UUID userId, UUID deviceId) {

        Device device = deviceRepository.findById(deviceId)
                .filter(d -> !d.isDeleted())
                .orElseThrow(() -> new AppException(ErrorCode.DEVICE_NOT_FOUND));

        checkHomeAccess(userId, getHomeId(device));
        homeAuthorizationService.requireDeviceAccess(userId, deviceId, AccessLevel.VIEW);

        MemberAccessContext ctx = homeAuthorizationService.loadAccessContext(getHomeId(device), userId);
        DeviceResponse res = mapWithOverride(device);
        if (res != null) {
            AccessLevel level = (ctx != null) ? homeAuthorizationService.effectiveLevel(ctx, device) : null;
            res.setAccessLevel(level != null ? level : AccessLevel.CONTROL);
            res.setIsFavorite(userFavoriteDeviceRepository != null
                    && userFavoriteDeviceRepository.existsByUserIdAndDeviceId(userId, deviceId));
            hydrateLatestSensorReadings(List.of(res));
        }
        return res;
    }

    /** Thiết bị mà người dùng này đã ghim vào mục yêu thích (riêng từng người). */
    private Set<UUID> favoriteDeviceIds(UUID userId) {
        if (userFavoriteDeviceRepository == null) {
            return Collections.emptySet();
        }
        Set<UUID> ids = userFavoriteDeviceRepository.findDeviceIdsByUserId(userId);
        return ids != null ? ids : Collections.emptySet();
    }

    private List<DeviceResponse> withUserFavorites(UUID userId, List<DeviceResponse> responses) {
        if (responses.isEmpty()) {
            return responses;
        }
        Set<UUID> favorites = favoriteDeviceIds(userId);
        // The in-memory cache retains these DTO instances and can share them across users.
        return responses.stream()
                .map(device -> device.toBuilder().isFavorite(favorites.contains(device.getId())).build())
                .collect(Collectors.toList());
    }

    private void hydrateLatestSensorReadings(List<DeviceResponse> responses) {
        if (sensorReadingRepository == null || responses == null || responses.isEmpty()) {
            return;
        }
        List<UUID> ids = responses.stream()
                .filter(java.util.Objects::nonNull)
                .map(DeviceResponse::getId)
                .filter(java.util.Objects::nonNull)
                .distinct()
                .toList();
        if (ids.isEmpty()) {
            return;
        }
        List<com.hesta.backend.entity.SensorReading> latestReadings = sensorReadingRepository.findLatestByDeviceIds(ids);
        if (latestReadings == null || latestReadings.isEmpty()) {
            return;
        }
        Map<UUID, List<com.hesta.backend.entity.SensorReading>> byDevice = latestReadings.stream()
                .filter(r -> r.getDevice() != null && r.getDevice().getId() != null)
                .collect(Collectors.groupingBy(r -> r.getDevice().getId()));

        for (DeviceResponse res : responses) {
            if (res == null || res.getId() == null) continue;
            List<com.hesta.backend.entity.SensorReading> readings = byDevice.get(res.getId());
            if (readings == null || readings.isEmpty()) continue;

            Map<String, Object> merged = res.getCurrentState() != null
                    ? new HashMap<>(res.getCurrentState())
                    : new HashMap<>();
            OffsetDateTime newestAt = res.getLastSeen();

            for (com.hesta.backend.entity.SensorReading reading : readings) {
                if (reading.getMetricType() == null || reading.getValue() == null) continue;
                java.math.BigDecimal bd = reading.getValue().stripTrailingZeros();
                Number numVal = bd.scale() <= 0 ? bd.longValue() : bd.doubleValue();
                String metric = reading.getMetricType().trim();
                String metricLower = metric.toLowerCase(java.util.Locale.ROOT);
                boolean isNewer = reading.getRecordedAt() != null
                        && (newestAt == null || reading.getRecordedAt().isAfter(newestAt));

                if (!merged.containsKey(metric) || isNewer) {
                    merged.put(metric, numVal);
                }
                if ("temp".equals(metricLower) || "temperature".equals(metricLower)) {
                    if (!merged.containsKey("temperature") || isNewer) merged.put("temperature", numVal);
                } else if ("hum".equals(metricLower) || "humid".equals(metricLower) || "humidity".equals(metricLower)) {
                    if (!merged.containsKey("humidity") || isNewer) merged.put("humidity", numVal);
                } else if ("light".equals(metricLower) || "light_sensor".equals(metricLower) || "lux".equals(metricLower) || "illuminance".equals(metricLower)) {
                    if (!merged.containsKey("lux") || isNewer) merged.put("lux", numVal);
                    if (("light".equals(metricLower) || "light_sensor".equals(metricLower)) && (!merged.containsKey("LIGHT_SENSOR") || isNewer)) {
                        merged.put("LIGHT_SENSOR", numVal);
                    }
                } else if ("motion".equals(metricLower) || "motion_sensor".equals(metricLower)) {
                    boolean detected = numVal.doubleValue() > 0;
                    if (!merged.containsKey("motion") || isNewer) merged.put("motion", detected);
                } else if ("smoke".equals(metricLower) || "smoke_sensor".equals(metricLower)) {
                    if (!merged.containsKey("smoke") || isNewer) merged.put("smoke", numVal);
                } else if ("smoke_detected".equals(metricLower)) {
                    if (!merged.containsKey("smoke") || isNewer) merged.put("smoke", numVal.doubleValue() > 0);
                } else if ("gas".equals(metricLower) || "gas_ppm".equals(metricLower)) {
                    if (!merged.containsKey("gas") || isNewer) merged.put("gas", numVal);
                    if (!merged.containsKey("gas_ppm") || isNewer) merged.put("gas_ppm", numVal);
                } else if ("flame".equals(metricLower) || "flame_sensor".equals(metricLower) || "fire".equals(metricLower)) {
                    boolean detected = numVal.doubleValue() > 0;
                    if (!merged.containsKey("flame") || isNewer) merged.put("flame", detected);
                }

                if (reading.getRecordedAt() != null && (newestAt == null || reading.getRecordedAt().isAfter(newestAt))) {
                    newestAt = reading.getRecordedAt();
                }
            }
            res.setCurrentState(merged);
            if (newestAt != null) {
                res.setLastSeen(newestAt);
            }
        }
    }



    @Override
    @Transactional(isolation = Isolation.READ_COMMITTED)
    public void updateDeviceStateFromMqtt(String nodeCode, String deviceIdStr, Map<String, Object> payload) {

        try {

            Device device = null;

            try {

                UUID deviceId = UUID.fromString(deviceIdStr);
                device = deviceRepository.findByIdWithNode(deviceId)
                        .or(() -> deviceRepository.findById(deviceId))
                        .orElse(null);
            } catch (IllegalArgumentException e) {

                if (nodeCode != null && !"unknown".equalsIgnoreCase(nodeCode)) {

                    device = deviceRepository.findByNodeCodeAndLocalId(nodeCode, deviceIdStr).orElse(null);

                }

                if (device == null) {

                    device = deviceRepository.findByLocalId(deviceIdStr).orElse(null);

                }

                if (device == null) {

                    device = deviceRepository.findByMqttTopicContaining(deviceIdStr).orElse(null);

                }

            }

            if (device == null) {

                System.err.println("Device not found: " + deviceIdStr);

                return;

            }



            boolean isGateOrDoor = device.getDeviceType() != null &&
                    ("GATE".equalsIgnoreCase(device.getDeviceType()) || "ROLLING_DOOR".equalsIgnoreCase(device.getDeviceType()) || "DOOR".equalsIgnoreCase(device.getDeviceType()) || "CURTAIN".equalsIgnoreCase(device.getDeviceType()));

            // Strip volatile keys already persisted by older backend versions so the comparison below is fair.
            Map<String, Object> prevState = device.getCurrentState() != null ? stripNonStateKeys(device.getCurrentState()) : new HashMap<>();

            Map<String, Object> newState;



            if (isGateOrDoor) {

                newState = new HashMap<>();

                Object stateVal = null;

                if (payload != null) {

                    stateVal = payload.get("state");

                    if (stateVal == null) {

                        stateVal = payload.get("status");

                    }

                }

                if (stateVal != null) {

                    newState.put("state", stateVal.toString().toUpperCase());

                } else if (prevState.containsKey("state")) {

                    newState.put("state", prevState.get("state"));

                }

            } else {

                newState = new HashMap<>(prevState);

                if (payload != null) {

                    for (Map.Entry<String, Object> entry : payload.entrySet()) {

                        if (!NON_STATE_KEYS.contains(entry.getKey())) {

                            newState.put(entry.getKey(), entry.getValue());

                        }

                    }

                }

            }

            device.setLastSeen(OffsetDateTime.now());

            boolean statusChanged = false;

            if (device.getStatus() != com.hesta.backend.enums.DeviceStatus.ONLINE) {

                device.setStatus(com.hesta.backend.enums.DeviceStatus.ONLINE);

                statusChanged = true;

            }
            if (device.getNode() != null
                    && device.getNode().getStatus() != com.hesta.backend.enums.EdgeNodeStatus.ONLINE) {
                device.getNode().setStatus(com.hesta.backend.enums.EdgeNodeStatus.ONLINE);
                if (edgeNodeRepository != null) {
                    edgeNodeRepository.save(device.getNode());
                }
            }

            // 2. Chặn Spam Heartbeat (Nếu trạng thái y hệt nhau và không đổi status, không làm gì thêm)

            if (prevState.equals(newState) && !statusChanged) {

                deviceRepository.save(device); // Lưu lastSeen và status ONLINE

                return; // Ngắt mạch, không lưu History, không bắn Websocket

            }



            // Cập nhật trạng thái mới

            device.setCurrentState(newState);

            deviceRepository.save(device);



            // 3. Throttling cho CẢM BIẾN (Chỉ lưu History 5 phút 1 lần)

            boolean shouldSaveHistory = true;

            if (device.getDeviceType() != null && device.getDeviceType().endsWith("SENSOR")  && !"MOTION_SENSOR".equalsIgnoreCase(device.getDeviceType())) {

                OffsetDateTime lastSave = lastSensorSaveTime.get(device.getId());

                if (lastSave != null && Duration.between(lastSave, OffsetDateTime.now()).toMinutes() < 5) {

                    shouldSaveHistory = false; // Bỏ qua ghi DB Lịch sử

                } else {

                    lastSensorSaveTime.put(device.getId(), OffsetDateTime.now());

                }

            }



            // Ghi Lịch sử nếu được phép

            if (shouldSaveHistory) {

                StateChangeSource source = StateChangeSource.MANUAL;

                if (payload.containsKey("source") && payload.get("source") != null) {

                    try {

                        source = StateChangeSource.valueOf(payload.get("source").toString().trim().toUpperCase());

                    } catch (IllegalArgumentException ignored) {

                        source = StateChangeSource.MANUAL;

                    }

                }

                DeviceStateHistory history = DeviceStateHistory.builder()

                    .device(device)

                    .previousState(prevState)

                    .newState(newState)

                    .source(source)

                    .changedAt(OffsetDateTime.now())

                    .build();

                deviceStateHistoryRepository.save(history);

                boolean isSensor = device.getDeviceType() != null && device.getDeviceType().endsWith("SENSOR");

                boolean hasPowerField = (prevState != null && prevState.containsKey("power")) || (newState != null && newState.containsKey("power"));

                boolean powerToggled = hasPowerField && (isPowerOn(prevState != null ? prevState.get("power") : null) != isPowerOn(newState != null ? newState.get("power") : null));

                if (deviceHealthService != null && !isSensor && powerToggled) {

                    try {

                        deviceHealthService.recordSwitch(device.getId());

                    } catch (Exception ignored) {}

                }
                // Power flipped without any command from us (wall switch, IR remote): still a habit of the user.
                if (behaviorEventRecorder != null && !isSensor && powerToggled && source == StateChangeSource.MANUAL
                        && !MqttDeviceCommandServiceImpl.commandedWithin(device.getId(), PHYSICAL_SWITCH_GRACE_MS)) {
                    try {
                        behaviorEventRecorder.recordPhysicalToggle(device, prevState, newState);
                    } catch (Exception ex) {
                        System.err.println("Could not record physical switch for device " + device.getId() + ": " + ex.getMessage());
                    }
                }
            }

            evictDeviceHistoryCache(device.getId());
            if (device.getHome() != null && device.getHome().getId() != null) {

                // A saved state can close a gap from throttled samples. A powered device can use updatedAt as its start time.
                boolean invalidatesEnergyCache = shouldSaveHistory || statusChanged
                        || EnergyPowerCalculator.isStateOn(device, prevState)
                        || EnergyPowerCalculator.isStateOn(device, newState);
                applicationEventPublisher.publishEvent(new DeviceStateChangedEvent(

                        device.getHome().getId(), twinSnapshotMapper.device(device), invalidatesEnergyCache));

            }



        } catch (IllegalArgumentException e) {

            System.err.println("Invalid payload or UUID format: " + e.getMessage());

        }

    }



    @Override

    @Transactional

    public DeviceResponse updateDeviceConfig(UUID userId, UUID deviceId, DeviceUpdateRequest request) {

        Device device = deviceRepository.findById(deviceId)

                .orElseThrow(() -> new AppException(ErrorCode.DEVICE_NOT_FOUND));



        checkHomeOwner(userId, getHomeId(device));



        if (request.getName() != null && !request.getName().trim().isEmpty()) {

            device.setName(request.getName().trim());

        }



        if (request.getRoomId() != null) {

            Room room = roomRepository.findById(request.getRoomId())

                    .orElseThrow(() -> new AppException(ErrorCode.ROOM_NOT_FOUND));

            if (!room.getHome().getId().equals(getHomeId(device))) {

                throw new AppException(ErrorCode.SCENE_DEVICE_HOME_MISMATCH);

            }

            device.setRoom(room);

        }



        if (request.getIcon() != null) {

            device.setIcon(request.getIcon());

        }

        if (request.getDigitalTwinX() != null) {

            device.setDigitalTwinX(request.getDigitalTwinX());

        }

        if (request.getDigitalTwinY() != null) {

            device.setDigitalTwinY(request.getDigitalTwinY());

        }

        if (request.getDigitalTwinZ() != null) {

            device.setDigitalTwinZ(request.getDigitalTwinZ());

        }



        if (request.getSettings() != null) {

            Map<String, Object> currentSettings = device.getSettings() != null ? new HashMap<>(device.getSettings()) : new HashMap<>();

            currentSettings.putAll(request.getSettings());

            device.setSettings(currentSettings);

        }



        Device saved = deviceRepository.save(device);
        UUID homeId = getHomeId(device);
        evictDeviceHistoryCache(deviceId);
        evictHomeDevicesAndActivityCache(homeId, true);
        if (energyAnalyticsService != null && homeId != null) {
            energyAnalyticsService.evictHomeAndDeviceCache(homeId, deviceId);
        }
        DeviceResponse res = DeviceResponse.fromEntity(saved);
        if (res != null) {
            res.setIsFavorite(userFavoriteDeviceRepository.existsByUserIdAndDeviceId(userId, deviceId));
        }
        return res;

    }



    @Override
    @Transactional
    public DeviceResponse setDeviceFavorite(UUID userId, UUID deviceId, boolean favorite) {
        Device device = deviceRepository.findById(deviceId)
                .filter(d -> !d.isDeleted())
                .orElseThrow(() -> new AppException(ErrorCode.DEVICE_NOT_FOUND));

        // Yêu thích chỉ ảnh hưởng hiển thị, nên thành viên có quyền xem thiết bị là đủ (không cần chủ nhà).
        checkHomeAccess(userId, getHomeId(device));
        homeAuthorizationService.requireDeviceAccess(userId, deviceId, AccessLevel.VIEW);

        if (favorite) {
            userFavoriteDeviceRepository.insertIfAbsent(UUID.randomUUID(), userId, deviceId);
        } else {
            userFavoriteDeviceRepository.deleteByUserIdAndDeviceId(userId, deviceId);
        }

        DeviceResponse res = mapWithOverride(device);
        if (res != null) {
            res.setIsFavorite(favorite);
        }
        return res;
    }



    @Override

    @Transactional

    public void removeDevice(UUID userId, UUID deviceId) {

        Device device = deviceRepository.findById(deviceId)

                .orElseThrow(() -> new AppException(ErrorCode.DEVICE_NOT_FOUND));



        UUID homeId = getHomeId(device);
        checkHomeOwner(userId, homeId);

        deviceReferenceCleaner.detach(deviceId);
        device.setDeleted(true);

        deviceRepository.save(device);
        evictDeviceHistoryCache(deviceId);
        evictHomeDevicesAndActivityCache(homeId, true);
        if (energyAnalyticsService != null && homeId != null) {
            energyAnalyticsService.evictHomeAndDeviceCache(homeId, deviceId);
        }
    }



    @Override

    @Transactional(readOnly = true)

    public List<com.hesta.backend.dto.response.DeviceStateHistoryResponse> getDeviceHistory(UUID userId, UUID deviceId) {

        Device device = deviceRepository.findById(deviceId)
                .filter(d -> !d.isDeleted())
                .orElseThrow(() -> new AppException(ErrorCode.DEVICE_NOT_FOUND));

        checkHomeAccess(userId, getHomeId(device));
        homeAuthorizationService.requireDeviceAccess(userId, deviceId, AccessLevel.VIEW);

        if (cacheService != null) {
            if (cacheService.isReadThroughCacheEnabled()) {
                java.util.Optional<List<com.hesta.backend.dto.response.DeviceStateHistoryResponse>> cachedOpt = cacheService.get(
                        HISTORY_CACHE_NAMESPACE,
                        deviceId.toString(),
                        new TypeReference<List<com.hesta.backend.dto.response.DeviceStateHistoryResponse>>() {}
                );
                if (cachedOpt.isPresent()) {
                    return cachedOpt.get();
                }
            }
        } else {
            CacheEntry<List<com.hesta.backend.dto.response.DeviceStateHistoryResponse>> cached = historyCache.get(deviceId);
            if (cached != null && !cached.isExpired()) {
                return cached.value();
            }
        }

        List<com.hesta.backend.dto.response.DeviceStateHistoryResponse> result = deviceStateHistoryRepository
                .findByDeviceIdOrderByChangedAtDesc(deviceId)
                .stream()

                .map(com.hesta.backend.dto.response.DeviceStateHistoryResponse::fromEntity)

                .collect(Collectors.toList());

        if (cacheService != null) {
            if (cacheService.isReadThroughCacheEnabled()) {
                cacheService.put(HISTORY_CACHE_NAMESPACE, deviceId.toString(), result, Duration.ofMillis(HISTORY_CACHE_TTL_MILLIS));
            }
        } else {
            historyCache.put(deviceId, new CacheEntry<>(result, System.currentTimeMillis() + HISTORY_CACHE_TTL_MILLIS));
        }
        return result;
    }

    @Override
    @Transactional(readOnly = true)
    public List<com.hesta.backend.dto.response.HomeActivityItemResponse> getHomeRecentActivity(
            UUID userId, UUID homeId, int limit) {
        checkHomeAccess(userId, homeId);
        MemberAccessContext ctx = homeAuthorizationService.loadAccessContext(homeId, userId);
        int clamped = Math.max(1, Math.min(limit, 50));
        String scopeKey = (ctx == null || ctx.isOwner() || ctx.scope() != AccessScope.CUSTOM)
                ? "ALL"
                : ("USER:" + (userId != null ? userId.toString() : "anon"));
        String cacheKey = homeId + ":" + scopeKey + ":" + clamped;

        if (cacheService != null && cacheService.isReadThroughCacheEnabled()) {
            java.util.Optional<List<com.hesta.backend.dto.response.HomeActivityItemResponse>> cached =
                    cacheService.get(
                            HOME_ACTIVITY_NAMESPACE,
                            cacheKey,
                            new TypeReference<List<com.hesta.backend.dto.response.HomeActivityItemResponse>>() {}
                    );
            if (cached.isPresent()) {
                return cached.get();
            }
        }

        List<Device> visibleDevices = deviceRepository.findByHomeIdWithRoomAndNode(homeId).stream()
                .filter(d -> !d.isDeleted())
                .filter(d -> {
                    if (ctx != null && !ctx.isOwner() && ctx.scope() == AccessScope.CUSTOM) {
                        AccessLevel level = homeAuthorizationService.effectiveLevel(ctx, d);
                        return level != null && level.canView();
                    }
                    return true;
                })
                .toList();

        if (visibleDevices.isEmpty()) {
            if (cacheService != null && cacheService.isReadThroughCacheEnabled()) {
                cacheService.put(HOME_ACTIVITY_NAMESPACE, cacheKey, Collections.emptyList(), HOME_ACTIVITY_CACHE_TTL);
            }
            return Collections.emptyList();
        }

        Map<UUID, Device> deviceById = visibleDevices.stream()
                .collect(Collectors.toMap(Device::getId, d -> d, (a, b) -> a));

        List<com.hesta.backend.dto.response.HomeActivityItemResponse> result = deviceStateHistoryRepository
                .findRecentByDeviceIds(
                        new ArrayList<>(deviceById.keySet()),
                        org.springframework.data.domain.PageRequest.of(0, clamped))
                .stream()
                .limit(clamped)
                .map(h -> {
                    UUID devId = h.getDevice() != null ? h.getDevice().getId() : null;
                    Device dev = devId != null ? deviceById.get(devId) : null;
                    return com.hesta.backend.dto.response.HomeActivityItemResponse.builder()
                            .id(h.getId())
                            .deviceId(devId)
                            .deviceName(dev != null ? dev.getName() : "Thiết bị")
                            .deviceType(dev != null ? dev.getDeviceType() : null)
                            .previousState(h.getPreviousState())
                            .newState(h.getNewState())
                            .source(h.getSource() != null ? h.getSource().name() : null)
                            .changedAt(h.getChangedAt())
                            .build();
                })
                .toList();

        if (cacheService != null && cacheService.isReadThroughCacheEnabled()) {
            cacheService.put(HOME_ACTIVITY_NAMESPACE, cacheKey, result, HOME_ACTIVITY_CACHE_TTL);
        }
        return result;
    }

    @Override
    public void evictDeviceHistoryCache(UUID deviceId) {
        if (deviceId != null) {
            historyCache.remove(deviceId);
            if (cacheService != null) {
                cacheService.evict(HISTORY_CACHE_NAMESPACE, deviceId.toString());
            }
        } else {
            historyCache.clear();
            if (cacheService != null) {
                cacheService.clearNamespace(HISTORY_CACHE_NAMESPACE);
            }
        }
    }

    private void evictHomeDevicesAndActivityCache(UUID homeId, boolean includeRooms) {
        if (cacheService == null || homeId == null) {
            return;
        }
        String prefix = homeId + ":";
        cacheService.evictByPrefix(HOME_DEVICES_NAMESPACE, prefix);
        cacheService.evictByPrefix(HOME_ACTIVITY_NAMESPACE, prefix);
        if (includeRooms) {
            cacheService.evictByPrefix(ROOMS_HOME_NAMESPACE, prefix);
        }
    }

    @org.springframework.transaction.event.TransactionalEventListener(
            phase = org.springframework.transaction.event.TransactionPhase.AFTER_COMMIT,
            fallbackExecution = true)
    @org.springframework.core.annotation.Order(org.springframework.core.Ordered.HIGHEST_PRECEDENCE)
    public void onDeviceStateChanged(DeviceStateChangedEvent event) {
        if (event == null) return;
        if (event.payload() != null && event.payload().deviceId() != null) {
            evictDeviceHistoryCache(event.payload().deviceId());
        }
        if (event.homeId() != null) {
            evictHomeDevicesAndActivityCache(event.homeId(), false);
        }
    }

    @org.springframework.transaction.event.TransactionalEventListener(
            phase = org.springframework.transaction.event.TransactionPhase.AFTER_COMMIT,
            fallbackExecution = true)
    @org.springframework.core.annotation.Order(org.springframework.core.Ordered.HIGHEST_PRECEDENCE)
    public void onSensorReadingUpdated(com.hesta.backend.dto.command.SensorReadingUpdatedEvent event) {
        if (event != null && event.homeId() != null && cacheService != null) {
            cacheService.evictByPrefix(HOME_DEVICES_NAMESPACE, event.homeId() + ":");
        }
    }

    @org.springframework.transaction.event.TransactionalEventListener(
            phase = org.springframework.transaction.event.TransactionPhase.AFTER_COMMIT,
            fallbackExecution = true)
    @org.springframework.core.annotation.Order(org.springframework.core.Ordered.HIGHEST_PRECEDENCE)
    public void onMemberAccessChanged(com.hesta.backend.event.MemberAccessChangedEvent event) {
        if (event != null && event.homeId() != null) {
            evictHomeDevicesAndActivityCache(event.homeId(), false);
        }
    }

    @Override

    @Transactional(readOnly = true)

    public byte[] exportDeviceHistoryCsv(UUID userId, UUID deviceId) {

        Device device = deviceRepository.findById(deviceId)
                .filter(d -> !d.isDeleted())
                .orElseThrow(() -> new AppException(ErrorCode.DEVICE_NOT_FOUND));

        checkHomeAccess(userId, getHomeId(device));
        homeAuthorizationService.requireDeviceAccess(userId, deviceId, AccessLevel.VIEW);

        List<DeviceStateHistory> histories = deviceStateHistoryRepository.findByDeviceIdOrderByChangedAtDesc(deviceId);

        return buildCsv(histories);

    }



    @Override

    @Transactional(readOnly = true)

    public byte[] exportHomeHistoryCsv(UUID userId, UUID homeId) {

        checkHomeAccess(userId, homeId);
        MemberAccessContext ctx = homeAuthorizationService.loadAccessContext(homeId, userId);
        List<Device> devices = deviceRepository.findByHomeId(homeId).stream()
                .filter(d -> !d.isDeleted())
                .filter(d -> {
                    if (ctx != null && !ctx.isOwner() && ctx.scope() == AccessScope.CUSTOM) {
                        AccessLevel level = homeAuthorizationService.effectiveLevel(ctx, d);
                        return level != null && level.canView();
                    }
                    return true;
                })
                .toList();
        List<UUID> deviceIds = devices.stream().map(Device::getId).toList();
        List<DeviceStateHistory> histories = deviceIds.isEmpty() ? Collections.emptyList()
                : deviceStateHistoryRepository.findByDeviceIdInOrderByChangedAtDesc(deviceIds);
        return buildCsv(histories);

    }



    private byte[] buildCsv(List<DeviceStateHistory> histories) {

        StringBuilder sb = new StringBuilder();

        // UTF-8 BOM so Microsoft Excel automatically decodes Vietnamese diacritics

        sb.append('\uFEFF');

        sb.append("ID,Thời Gian,Thiết Bị,Phòng,Nguồn Kích Hoạt,Trạng Thái Trước,Trạng Thái Sau,Người Thực Hiện\n");

        java.time.format.DateTimeFormatter dtf = java.time.format.DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss");



        // Giới hạn an toàn tối đa 2000 dòng chống OOM

        List<DeviceStateHistory> safeList = histories.size() > 2000 ? histories.subList(0, 2000) : histories;



        for (DeviceStateHistory h : safeList) {

            String id = h.getId() != null ? h.getId().toString() : "";

            String time = h.getChangedAt() != null ? h.getChangedAt().format(dtf) : "";

            String devName = h.getDevice() != null ? h.getDevice().getName() : "";

            String roomName = (h.getDevice() != null && h.getDevice().getRoom() != null) ? h.getDevice().getRoom().getName() : "N/A";

            String source = h.getSource() != null ? h.getSource().name() : "MANUAL";

            String prev = formatStateHumanReadable(h.getPreviousState());

            String curr = formatStateHumanReadable(h.getNewState());

            String user = h.getChangedBy() != null ? (h.getChangedBy().getFullName() != null ? h.getChangedBy().getFullName() : h.getChangedBy().getEmail()) : "Hệ thống";



            sb.append(escapeCsv(id)).append(",")

              .append(escapeCsv(time)).append(",")

              .append(escapeCsv(devName)).append(",")

              .append(escapeCsv(roomName)).append(",")

              .append(escapeCsv(source)).append(",")

              .append(escapeCsv(prev)).append(",")

              .append(escapeCsv(curr)).append(",")

              .append(escapeCsv(user)).append("\n");

        }

        return sb.toString().getBytes(java.nio.charset.StandardCharsets.UTF_8);

    }



    private String escapeCsv(String value) {

        if (value == null) return "\"\"";

        String trimmed = value.trim();

        if (trimmed.startsWith("=") || trimmed.startsWith("+") || trimmed.startsWith("-") || trimmed.startsWith("@")) {

            value = "'" + value;

        }

        String escaped = value.replace("\"", "\"\"");

        return "\"" + escaped + "\"";

    }



    @Override

    @Transactional(readOnly = true)

    public byte[] exportDeviceHistoryExcel(UUID userId, UUID deviceId, OffsetDateTime from, OffsetDateTime to) {

        Device device = deviceRepository.findById(deviceId)
                .filter(d -> !d.isDeleted())
                .orElseThrow(() -> new AppException(ErrorCode.DEVICE_NOT_FOUND));

        checkHomeAccess(userId, getHomeId(device));
        homeAuthorizationService.requireDeviceAccess(userId, deviceId, AccessLevel.VIEW);

        List<DeviceStateHistory> histories;

        if (from != null && to != null) {

            histories = deviceStateHistoryRepository.findByDeviceIdAndChangedAtBetweenOrderByChangedAtAsc(deviceId, from, to);

        } else if (from != null) {

            histories = deviceStateHistoryRepository.findByDeviceIdAndChangedAtBetweenOrderByChangedAtAsc(deviceId, from, OffsetDateTime.now());

        } else {

            // Mặc định an toàn 30 ngày gần nhất nếu không chỉ định mốc thời gian

            OffsetDateTime defaultFrom = OffsetDateTime.now().minusDays(30);

            histories = deviceStateHistoryRepository.findByDeviceIdAndChangedAtBetweenOrderByChangedAtAsc(deviceId, defaultFrom, OffsetDateTime.now());

            if (histories.isEmpty()) {

                histories = deviceStateHistoryRepository.findByDeviceIdOrderByChangedAtDesc(deviceId);

            }

        }



        // Giới hạn an toàn tối đa 2000 dòng để bảo vệ JVM heap

        if (histories.size() > 2000) {

            histories = histories.subList(0, 2000);

        }



        try (org.apache.poi.xssf.usermodel.XSSFWorkbook workbook = new org.apache.poi.xssf.usermodel.XSSFWorkbook()) {

            org.apache.poi.ss.usermodel.Sheet sheet = workbook.createSheet("Lịch sử trạng thái");



            // Header styling

            org.apache.poi.ss.usermodel.CellStyle headerStyle = workbook.createCellStyle();

            org.apache.poi.ss.usermodel.Font headerFont = workbook.createFont();

            headerFont.setBold(true);

            headerFont.setColor(org.apache.poi.ss.usermodel.IndexedColors.WHITE.getIndex());

            headerStyle.setFont(headerFont);

            headerStyle.setFillForegroundColor(org.apache.poi.ss.usermodel.IndexedColors.ROYAL_BLUE.getIndex());

            headerStyle.setFillPattern(org.apache.poi.ss.usermodel.FillPatternType.SOLID_FOREGROUND);

            headerStyle.setAlignment(org.apache.poi.ss.usermodel.HorizontalAlignment.CENTER);



            // ON state style (Green background / font)

            org.apache.poi.ss.usermodel.CellStyle onStyle = workbook.createCellStyle();

            org.apache.poi.ss.usermodel.Font onFont = workbook.createFont();

            onFont.setBold(true);

            onFont.setColor(org.apache.poi.ss.usermodel.IndexedColors.DARK_GREEN.getIndex());

            onStyle.setFont(onFont);

            onStyle.setFillForegroundColor(org.apache.poi.ss.usermodel.IndexedColors.LIGHT_GREEN.getIndex());

            onStyle.setFillPattern(org.apache.poi.ss.usermodel.FillPatternType.SOLID_FOREGROUND);



            // OFF state style (Gray background / font)

            org.apache.poi.ss.usermodel.CellStyle offStyle = workbook.createCellStyle();

            org.apache.poi.ss.usermodel.Font offFont = workbook.createFont();

            offFont.setColor(org.apache.poi.ss.usermodel.IndexedColors.GREY_50_PERCENT.getIndex());

            offStyle.setFont(offFont);

            offStyle.setFillForegroundColor(org.apache.poi.ss.usermodel.IndexedColors.GREY_25_PERCENT.getIndex());

            offStyle.setFillPattern(org.apache.poi.ss.usermodel.FillPatternType.SOLID_FOREGROUND);



            String[] headers = {"STT", "Thời Gian", "Thiết Bị", "Phòng", "Nguồn Kích Hoạt", "Trạng Thái Trước", "Trạng Thái Sau", "Người Thực Hiện"};

            org.apache.poi.ss.usermodel.Row headerRow = sheet.createRow(0);

            for (int i = 0; i < headers.length; i++) {

                org.apache.poi.ss.usermodel.Cell cell = headerRow.createCell(i);

                cell.setCellValue(headers[i]);

                cell.setCellStyle(headerStyle);

            }



            java.time.format.DateTimeFormatter dtf = java.time.format.DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss");

            int rowIdx = 1;

            for (DeviceStateHistory h : histories) {

                org.apache.poi.ss.usermodel.Row row = sheet.createRow(rowIdx++);

                row.createCell(0).setCellValue(rowIdx - 1);

                row.createCell(1).setCellValue(h.getChangedAt() != null ? h.getChangedAt().format(dtf) : "");

                row.createCell(2).setCellValue(sanitizeForExcel(h.getDevice() != null ? h.getDevice().getName() : ""));

                row.createCell(3).setCellValue(sanitizeForExcel((h.getDevice() != null && h.getDevice().getRoom() != null) ? h.getDevice().getRoom().getName() : "N/A"));

                row.createCell(4).setCellValue(sanitizeForExcel(h.getSource() != null ? h.getSource().name() : "MANUAL"));



                String prev = formatStateHumanReadable(h.getPreviousState());

                String curr = formatStateHumanReadable(h.getNewState());



                row.createCell(5).setCellValue(sanitizeForExcel(prev));



                org.apache.poi.ss.usermodel.Cell currCell = row.createCell(6);

                currCell.setCellValue(sanitizeForExcel(curr));



                boolean isOn = isStateOn(h.getNewState());

                currCell.setCellStyle(isOn ? onStyle : offStyle);



                String user = h.getChangedBy() != null ? (h.getChangedBy().getFullName() != null ? h.getChangedBy().getFullName() : h.getChangedBy().getEmail()) : "Hệ thống";

                row.createCell(7).setCellValue(sanitizeForExcel(user));

            }



            for (int i = 0; i < headers.length; i++) {

                sheet.autoSizeColumn(i);

            }



            java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();

            workbook.write(out);

            return out.toByteArray();

        } catch (Exception e) {

            throw new RuntimeException("Lỗi khi tạo file Excel lịch sử thiết bị: " + e.getMessage(), e);

        }

    }



    private String formatStateHumanReadable(Map<String, Object> state) {

        if (state == null || state.isEmpty()) return "Không xác định";



        if (state.containsKey("state") && state.get("state") != null) {

            String s = state.get("state").toString().toUpperCase();

            if ("OPEN".equals(s)) return "MỞ";

            if ("CLOSED".equals(s)) return "ĐÓNG";

            if ("OPENING".equals(s)) return "ĐANG MỞ";

            if ("CLOSING".equals(s)) return "ĐANG ĐÓNG";

            if ("STOPPED".equals(s)) return "DỪNG LẠI";

        }



        boolean isOn = isStateOn(state);

        if (!isOn) return "TẮT";



        List<String> details = new ArrayList<>();

        if (state.get("brightness") != null) {

            details.add("Sáng: " + state.get("brightness") + "%");

        }

        if (state.get("temperature") != null) {

            details.add("Nhiệt độ: " + state.get("temperature") + "°C");

        }

        if (state.get("mode") != null) {

            details.add("Chế độ: " + state.get("mode"));

        }

        if (state.get("fan") != null) {

            details.add("Gió: " + state.get("fan"));

        }

        if (state.get("speed") != null) {

            details.add("Tốc độ: " + state.get("speed"));

        }

        if (state.get("color") instanceof Map<?, ?> colorMap) {

            Object r = colorMap.get("r");

            Object g = colorMap.get("g");

            Object b = colorMap.get("b");

            if (r != null && g != null && b != null) {

                details.add(String.format("RGB(%s, %s, %s)", r, g, b));

            }

        }



        if (details.isEmpty()) {

            return "BẬT";

        }

        return "BẬT (" + String.join(", ", details) + ")";

    }



    private boolean isStateOn(Map<String, Object> state) {

        if (state == null || state.isEmpty()) return false;

        Object power = state.get("power");

        if (power != null) {

            if (power instanceof Boolean b) return b;

            String pStr = power.toString().trim().toUpperCase();

            if ("ON".equals(pStr) || "TRUE".equals(pStr) || "1".equals(pStr)) return true;

        }

        Object status = state.get("status");

        if (status != null) {

            String sStr = status.toString().trim().toUpperCase();

            if ("ON".equals(sStr) || "OPEN".equals(sStr) || "ACTIVE".equals(sStr)) return true;

        }

        Object stateVal = state.get("state");

        if (stateVal != null) {

            if (stateVal instanceof Boolean b) return b;

            String sStr = stateVal.toString().trim().toUpperCase();

            if ("ON".equals(sStr) || "TRUE".equals(sStr) || "OPEN".equals(sStr)) return true;

        }

        return false;

    }



    private String sanitizeForExcel(String value) {

        if (value == null) return "";

        String trimmed = value.trim();

        if (trimmed.startsWith("=") || trimmed.startsWith("+") || trimmed.startsWith("-") || trimmed.startsWith("@")) {

            return "'" + value;

        }

        return value;

    }



    public static Map<String, List<String>> resolveDeviceCapabilities(Device device) {

        Map<String, List<String>> result = new java.util.LinkedHashMap<>();

        if (device != null && device.getCapabilities() != null && !device.getCapabilities().isEmpty()) {

            for (Map.Entry<String, List<String>> entry : device.getCapabilities().entrySet()) {

                String key = entry.getKey() != null ? entry.getKey().trim().toUpperCase(java.util.Locale.ROOT) : "";

                if (key.isBlank()) continue;

                List<String> actions = new java.util.ArrayList<>();

                if (entry.getValue() != null) {

                    for (String act : entry.getValue()) {

                        if (act != null && !act.isBlank()) {

                            actions.add(act.trim().toUpperCase(java.util.Locale.ROOT));

                        }

                    }

                }

                result.put(key, actions);

            }

        }



        if (result.isEmpty() && device != null) {

            String type = device.getDeviceType() != null ? device.getDeviceType().trim().toUpperCase(java.util.Locale.ROOT) : "";

            switch (type) {

                case "LIGHT", "LED" -> {

                    result.put("POWER", List.of("TURN_ON", "TURN_OFF", "TOGGLE"));

                    result.put("BRIGHTNESS", List.of("SET_BRIGHTNESS"));

                }

                case "LED_RGB" -> {

                    result.put("POWER", List.of("TURN_ON", "TURN_OFF", "TOGGLE"));

                    result.put("BRIGHTNESS", List.of("SET_BRIGHTNESS"));

                    result.put("COLOR", List.of("SET_RGB", "SET_COLOR"));

                }

                case "SMART_PLUG", "SOCKET" -> {

                    result.put("POWER", List.of("TURN_ON", "TURN_OFF", "TOGGLE"));

                }

                case "FAN" -> {

                    result.put("POWER", List.of("TURN_ON", "TURN_OFF", "TOGGLE"));

                    result.put("SPEED", List.of("SET_SPEED", "SET_FAN"));

                }

                case "AIR_CONDITIONER", "AC" -> {

                    result.put("POWER", List.of("TURN_ON", "TURN_OFF", "TOGGLE", "SET_POWER"));

                    result.put("TEMPERATURE", List.of("SET_TEMPERATURE", "TEMPERATURE_PLUS", "TEMPERATURE_MINUS"));

                    result.put("SPEED", List.of("SET_FAN", "SET_SPEED"));

                    result.put("MODE", List.of("SET_MODE"));

                    result.put("SWING", List.of("SET_SWING"));

                    result.put("TIMER", List.of("SET_TIMER", "CANCEL_TIMER"));

                }

                case "GATE", "GATE_MOTOR", "ROLLING_DOOR", "DOOR", "CURTAIN" -> {

                    result.put("GATE", List.of("OPEN", "CLOSE", "STOP", "GATE_OPEN", "GATE_CLOSE", "GATE_STOP"));
                    // The main door is a servo that can stop at any angle (0–90°).
                    if ("DOOR".equals(type)) result.put("POSITION", List.of("SET_ANGLE"));
                }

                case "IR_REMOTE" -> {

                    result.put("POWER", List.of("TURN_ON", "TURN_OFF", "TOGGLE"));

                    result.put("TEMPERATURE", List.of("SET_TEMPERATURE"));

                    result.put("SPEED", List.of("SET_FAN", "SET_SPEED"));

                    result.put("MODE", List.of("SET_MODE"));

                    result.put("IR_TRANSMIT", List.of("SEND_IR_CODE"));

                }

                case "TEMP_HUMID_SENSOR" -> {

                    result.put("TEMPERATURE_READ", List.of());

                    result.put("HUMIDITY_READ", List.of());

                }

                case "MOTION_SENSOR" -> {

                    result.put("MOTION_DETECT", List.of());

                }

                case "SMOKE_SENSOR" -> {

                    result.put("SMOKE_DETECT", List.of());

                }
                case "FLAME_SENSOR" -> {
                    result.put("FLAME_DETECT", List.of());
                }
                case "CAMERA_AI" -> {

                    result.put("AI_FALL_DETECT", List.of("SET_AI_MODE"));

                    result.put("AI_INTRUSION_DETECT", List.of("SET_AI_MODE"));

                }

                case "TV" -> {
                    result.put("POWER", List.of("TURN_ON", "TURN_OFF", "TOGGLE", "POWER_ON", "POWER_OFF", "SET_POWER"));
                    result.put("VOLUME", List.of("VOL_UP", "VOL_DOWN", "MUTE"));
                    result.put("CHANNEL", List.of("CH_UP", "CH_DOWN", "SET_CHANNEL"));
                    result.put("NAVIGATION", List.of("UP", "DOWN", "LEFT", "RIGHT", "OK", "HOME", "BACK", "MENU", "INPUT"));
                    result.put("IR_TRANSMIT", List.of("SEND_IR_CODE", "SEND_BUTTON"));
                }

                case "WATER_PUMP" -> {
                    result.put("POWER", List.of("TURN_ON", "TURN_OFF", "TOGGLE", "MOTOR_ON", "MOTOR_OFF"));
                }

                case "LUX_SENSOR", "LIGHT_SENSOR" -> {
                    result.put("LIGHT_READ", List.of());
                }

                default -> {

                    if (type.contains("SENSOR")) {

                        result.put("SENSOR", List.of());

                    } else {

                        result.put("POWER", List.of("TURN_ON", "TURN_OFF", "TOGGLE"));

                    }

                }

            }

        }

        return result;

    }



    public static List<String> extractSupportedActions(Map<String, List<String>> capabilities) {

        java.util.Set<String> actions = new java.util.LinkedHashSet<>();

        if (capabilities != null) {

            for (Map.Entry<String, List<String>> entry : capabilities.entrySet()) {

                if (entry.getValue() != null && !entry.getValue().isEmpty()) {

                    actions.addAll(entry.getValue());

                } else {

                    String key = entry.getKey() != null ? entry.getKey().toUpperCase(java.util.Locale.ROOT) : "";

                    switch (key) {

                        case "POWER" -> actions.addAll(List.of("TURN_ON", "TURN_OFF", "TOGGLE", "SET_POWER"));

                        case "BRIGHTNESS" -> actions.addAll(List.of("SET_BRIGHTNESS", "INCREASE_BRIGHTNESS", "DECREASE_BRIGHTNESS"));

                        case "COLOR", "RGB" -> actions.addAll(List.of("SET_RGB", "SET_COLOR"));

                        case "TEMPERATURE", "TEMP" -> actions.addAll(List.of("SET_TEMPERATURE", "TEMPERATURE_PLUS", "TEMPERATURE_MINUS"));

                        case "SPEED", "FAN" -> actions.addAll(List.of("SET_FAN", "SET_SPEED"));

                        case "MODE" -> actions.add("SET_MODE");

                        case "SWING" -> actions.add("SET_SWING");

                        case "TIMER" -> actions.addAll(List.of("SET_TIMER", "CANCEL_TIMER"));

                        case "GATE", "DOOR" -> actions.addAll(List.of("OPEN", "CLOSE", "STOP", "GATE_OPEN", "GATE_CLOSE", "GATE_STOP"));

                    }

                }

            }

        }

        return new java.util.ArrayList<>(actions);

    }



    public static List<String> extractSupportedAttributes(Device device, Map<String, List<String>> capabilities) {

        java.util.Set<String> attrs = new java.util.LinkedHashSet<>();

        if (capabilities != null) {

            for (String key : capabilities.keySet()) {

                switch (key.toUpperCase(java.util.Locale.ROOT)) {

                    case "POWER" -> attrs.add("power");

                    case "BRIGHTNESS" -> attrs.add("brightness");

                    case "COLOR", "RGB" -> { attrs.add("color"); attrs.add("r"); attrs.add("g"); attrs.add("b"); }

                    case "TEMPERATURE", "TEMP", "TEMPERATURE_READ" -> attrs.add("temperature");

                    case "HUMIDITY", "HUMIDITY_READ" -> attrs.add("humidity");

                    case "MOTION", "MOTION_DETECT" -> attrs.add("motion");

                    case "SMOKE", "SMOKE_DETECT" -> attrs.add("smoke");
                    case "FLAME", "FLAME_DETECT" -> attrs.add("flame");
                    case "SPEED", "FAN" -> { attrs.add("speed"); attrs.add("fan"); }

                    case "MODE" -> attrs.add("mode");

                    case "SWING" -> attrs.add("swing");

                    case "TIMER" -> { attrs.add("timerEnabled"); attrs.add("timerHour"); }

                    case "GATE", "DOOR" -> attrs.add("state");

                }

            }

        }

        if (device != null && device.getCurrentState() != null) {

            attrs.addAll(device.getCurrentState().keySet());

        }

        String type = device != null && device.getDeviceType() != null ? device.getDeviceType().toUpperCase(java.util.Locale.ROOT) : "";

        if (type.contains("TEMP") || type.contains("DHT")) {

            attrs.add("temperature");

            attrs.add("humidity");

        }

        if (type.contains("MOTION") || type.contains("PIR")) {

            attrs.add("motion");

        }

        if (type.contains("SMOKE") || type.contains("GAS")) {

            attrs.add("smoke");

        }
        if (type.contains("FLAME") || type.contains("FIRE")) {
            attrs.add("flame");
        }
        return new java.util.ArrayList<>(attrs);

    }



    public static com.hesta.backend.dto.response.DeviceCapabilityInfoResponse toDeviceCapabilityInfo(Device device) {

        if (device == null) return null;

        Map<String, List<String>> caps = resolveDeviceCapabilities(device);

        List<String> actions = extractSupportedActions(caps);

        List<String> attributes = extractSupportedAttributes(device, caps);

        String type = device.getDeviceType() != null ? device.getDeviceType().toUpperCase(java.util.Locale.ROOT) : "";

        boolean isSensor = type.contains("SENSOR")

                || caps.containsKey("TEMPERATURE_READ")

                || caps.containsKey("HUMIDITY_READ")

                || caps.containsKey("MOTION_DETECT")

                || caps.containsKey("SMOKE_DETECT")
                || caps.containsKey("FLAME_DETECT")
                || caps.containsKey("SENSOR");

        boolean isActionable = !actions.isEmpty();



        return com.hesta.backend.dto.response.DeviceCapabilityInfoResponse.builder()

                .id(device.getId())

                .homeId(device.getHome() != null ? device.getHome().getId() : null)

                .roomId(device.getRoom() != null ? device.getRoom().getId() : null)

                .roomName(device.getRoom() != null ? device.getRoom().getName() : null)

                .name(device.getName())

                .deviceType(device.getDeviceType())

                .status(device.getStatus() != null ? device.getStatus().name() : null)

                .icon(device.getIcon())

                .capabilities(caps)

                .supportedActions(actions)

                .supportedAttributes(attributes)

                .currentState(device.getCurrentState() != null ? device.getCurrentState() : Map.of())

                .sensor(isSensor)

                .actionable(isActionable)

                .build();

    }



    @Override

    @Transactional(readOnly = true)

    public com.hesta.backend.dto.response.HomeCapabilitiesResponse getHomeCapabilities(UUID userId, UUID homeId) {

        checkHomeAccess(userId, homeId);
        MemberAccessContext ctx = homeAuthorizationService.loadAccessContext(homeId, userId);
        List<Device> devices = deviceRepository.findByHomeId(homeId).stream()
                .filter(d -> !d.isDeleted())
                .filter(d -> {
                    if (ctx != null && !ctx.isOwner() && ctx.scope() == AccessScope.CUSTOM) {
                        AccessLevel level = homeAuthorizationService.effectiveLevel(ctx, d);
                        return level != null && level.canView();
                    }
                    return true;
                })
                .toList();
        List<com.hesta.backend.dto.response.DeviceCapabilityInfoResponse> deviceInfos = devices.stream()

                .map(DeviceServiceImpl::toDeviceCapabilityInfo)

                .collect(Collectors.toList());



        Map<String, java.util.Set<UUID>> devicesByCap = new java.util.LinkedHashMap<>();

        devicesByCap.put("POWER", new java.util.LinkedHashSet<>());

        devicesByCap.put("BRIGHTNESS", new java.util.LinkedHashSet<>());

        devicesByCap.put("COLOR", new java.util.LinkedHashSet<>());

        devicesByCap.put("TEMPERATURE", new java.util.LinkedHashSet<>());

        devicesByCap.put("SPEED", new java.util.LinkedHashSet<>());

        devicesByCap.put("MODE", new java.util.LinkedHashSet<>());

        devicesByCap.put("GATE", new java.util.LinkedHashSet<>());

        devicesByCap.put("SENSOR", new java.util.LinkedHashSet<>());



        java.util.Set<String> allActions = new java.util.LinkedHashSet<>();

        java.util.Set<String> sensorAttrs = new java.util.LinkedHashSet<>();



        for (com.hesta.backend.dto.response.DeviceCapabilityInfoResponse dev : deviceInfos) {

            allActions.addAll(dev.getSupportedActions());

            if (dev.isSensor()) {

                devicesByCap.get("SENSOR").add(dev.getId());

                sensorAttrs.addAll(dev.getSupportedAttributes());

            }

            Map<String, List<String>> caps = dev.getCapabilities();

            if (caps != null) {

                if (caps.containsKey("POWER")) devicesByCap.get("POWER").add(dev.getId());

                if (caps.containsKey("BRIGHTNESS")) devicesByCap.get("BRIGHTNESS").add(dev.getId());

                if (caps.containsKey("COLOR") || caps.containsKey("RGB")) devicesByCap.get("COLOR").add(dev.getId());

                if (caps.containsKey("TEMPERATURE") || caps.containsKey("TEMP")) devicesByCap.get("TEMPERATURE").add(dev.getId());

                if (caps.containsKey("SPEED") || caps.containsKey("FAN")) devicesByCap.get("SPEED").add(dev.getId());

                if (caps.containsKey("MODE")) devicesByCap.get("MODE").add(dev.getId());

                if (caps.containsKey("GATE") || caps.containsKey("DOOR")) devicesByCap.get("GATE").add(dev.getId());

            }

        }



        List<com.hesta.backend.dto.response.CapabilityGroupResponse> capabilityGroups = new java.util.ArrayList<>();

        if (!devicesByCap.get("POWER").isEmpty()) {

            capabilityGroups.add(com.hesta.backend.dto.response.CapabilityGroupResponse.builder()

                    .code("POWER").label("Bật / Tắt nguồn").icon("power")

                    .actions(List.of("TURN_ON", "TURN_OFF", "TOGGLE"))

                    .deviceIds(new java.util.ArrayList<>(devicesByCap.get("POWER")))

                    .deviceCount(devicesByCap.get("POWER").size()).build());

        }

        if (!devicesByCap.get("BRIGHTNESS").isEmpty()) {

            capabilityGroups.add(com.hesta.backend.dto.response.CapabilityGroupResponse.builder()

                    .code("BRIGHTNESS").label("Độ sáng ánh sáng").icon("sun")

                    .actions(List.of("SET_BRIGHTNESS"))

                    .deviceIds(new java.util.ArrayList<>(devicesByCap.get("BRIGHTNESS")))

                    .deviceCount(devicesByCap.get("BRIGHTNESS").size()).build());

        }

        if (!devicesByCap.get("COLOR").isEmpty()) {

            capabilityGroups.add(com.hesta.backend.dto.response.CapabilityGroupResponse.builder()

                    .code("COLOR").label("Màu sắc ánh sáng RGB").icon("palette")

                    .actions(List.of("SET_COLOR"))

                    .deviceIds(new java.util.ArrayList<>(devicesByCap.get("COLOR")))

                    .deviceCount(devicesByCap.get("COLOR").size()).build());

        }

        if (!devicesByCap.get("TEMPERATURE").isEmpty()) {

            capabilityGroups.add(com.hesta.backend.dto.response.CapabilityGroupResponse.builder()

                    .code("TEMPERATURE").label("Cài đặt nhiệt độ điều hòa").icon("snowflake")

                    .actions(List.of("SET_TEMPERATURE"))

                    .deviceIds(new java.util.ArrayList<>(devicesByCap.get("TEMPERATURE")))

                    .deviceCount(devicesByCap.get("TEMPERATURE").size()).build());

        }

        if (!devicesByCap.get("SPEED").isEmpty()) {

            capabilityGroups.add(com.hesta.backend.dto.response.CapabilityGroupResponse.builder()

                    .code("SPEED").label("Tốc độ gió & quạt").icon("wind")

                    .actions(List.of("SET_SPEED"))

                    .deviceIds(new java.util.ArrayList<>(devicesByCap.get("SPEED")))

                    .deviceCount(devicesByCap.get("SPEED").size()).build());

        }

        if (!devicesByCap.get("MODE").isEmpty()) {

            capabilityGroups.add(com.hesta.backend.dto.response.CapabilityGroupResponse.builder()

                    .code("MODE").label("Chế độ vận hành").icon("refresh-cw")

                    .actions(List.of("SET_MODE"))

                    .deviceIds(new java.util.ArrayList<>(devicesByCap.get("MODE")))

                    .deviceCount(devicesByCap.get("MODE").size()).build());

        }

        if (!devicesByCap.get("GATE").isEmpty()) {

            capabilityGroups.add(com.hesta.backend.dto.response.CapabilityGroupResponse.builder()

                    .code("GATE").label("Đóng / Mở cửa & cổng").icon("door-closed")

                    .actions(List.of("OPEN", "CLOSE", "STOP"))

                    .deviceIds(new java.util.ArrayList<>(devicesByCap.get("GATE")))

                    .deviceCount(devicesByCap.get("GATE").size()).build());

        }

        if (!devicesByCap.get("SENSOR").isEmpty()) {

            capabilityGroups.add(com.hesta.backend.dto.response.CapabilityGroupResponse.builder()

                    .code("SENSOR").label("Cảm biến môi trường & an ninh").icon("activity")

                    .actions(List.of())

                    .deviceIds(new java.util.ArrayList<>(devicesByCap.get("SENSOR")))

                    .deviceCount(devicesByCap.get("SENSOR").size()).build());

        }



        allActions.add("SET_STATE");



        return com.hesta.backend.dto.response.HomeCapabilitiesResponse.builder()

                .homeId(homeId)

                .devices(deviceInfos)

                .capabilities(capabilityGroups)

                .actionTypes(new java.util.ArrayList<>(allActions))

                .sensorAttributes(new java.util.ArrayList<>(sensorAttrs))

                .build();

    }



    @Override

    @Transactional(readOnly = true)

    public com.hesta.backend.dto.response.DeviceCapabilityInfoResponse getDeviceCapabilities(UUID userId, UUID deviceId) {

        Device device = deviceRepository.findById(deviceId)
                .filter(d -> !d.isDeleted())
                .orElseThrow(() -> new AppException(ErrorCode.DEVICE_NOT_FOUND));
        checkHomeAccess(userId, getHomeId(device));
        homeAuthorizationService.requireDeviceAccess(userId, deviceId, AccessLevel.VIEW);
        return toDeviceCapabilityInfo(device);

    }

}

