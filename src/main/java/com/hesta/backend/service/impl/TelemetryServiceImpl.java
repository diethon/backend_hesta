package com.hesta.backend.service.impl;

import com.hesta.backend.dto.command.SensorReadingUpdatedEvent;
import com.hesta.backend.dto.event.TelemetryAnomalyEvent;
import com.hesta.backend.dto.request.TelemetryPayload;
import com.hesta.backend.entity.Device;
import com.hesta.backend.entity.EdgeNode;
import com.hesta.backend.entity.SensorReading;
import com.hesta.backend.enums.DeviceStatus;
import com.hesta.backend.enums.EdgeNodeStatus;
import com.hesta.backend.mapper.TwinSnapshotMapper;
import com.hesta.backend.realtime.model.RealtimeEvent;
import com.hesta.backend.realtime.model.RealtimeEventType;
import com.hesta.backend.realtime.publisher.RealtimeEventPublisher;
import com.hesta.backend.repository.DeviceRepository;
import com.hesta.backend.repository.EdgeNodeRepository;
import com.hesta.backend.repository.SensorReadingRepository;
import com.hesta.backend.service.AnomalyDetectionService;
import com.hesta.backend.service.TelemetryService;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.context.ApplicationEventPublisher;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Isolation;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.event.TransactionPhase;
import org.springframework.transaction.event.TransactionalEventListener;
import org.springframework.transaction.support.TransactionSynchronization;
import org.springframework.transaction.support.TransactionSynchronizationManager;

import java.math.BigDecimal;
import java.time.Duration;
import java.time.OffsetDateTime;
import java.util.HashMap;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;

@Slf4j
@Service
public class TelemetryServiceImpl implements TelemetryService {

    private final DeviceRepository deviceRepository;
    private final SensorReadingRepository sensorReadingRepository;
    private final EdgeNodeRepository edgeNodeRepository;
    private final RealtimeEventPublisher realtimeEventPublisher;
    private final AnomalyDetectionService anomalyDetectionService;
    private final ApplicationEventPublisher applicationEventPublisher;
    private final TwinSnapshotMapper twinSnapshotMapper;

    @Autowired(required = false)
    private com.hesta.backend.energy.EnergyRollupService energyRollupService;

    @Autowired
    public TelemetryServiceImpl(
            DeviceRepository deviceRepository,
            SensorReadingRepository sensorReadingRepository,
            EdgeNodeRepository edgeNodeRepository,
            RealtimeEventPublisher realtimeEventPublisher,
            @Autowired(required = false) AnomalyDetectionService anomalyDetectionService,
            @Autowired(required = false) ApplicationEventPublisher applicationEventPublisher,
            @Autowired(required = false) TwinSnapshotMapper twinSnapshotMapper
    ) {
        this.deviceRepository = deviceRepository;
        this.sensorReadingRepository = sensorReadingRepository;
        this.edgeNodeRepository = edgeNodeRepository;
        this.realtimeEventPublisher = realtimeEventPublisher;
        this.anomalyDetectionService = anomalyDetectionService;
        this.applicationEventPublisher = applicationEventPublisher;
        this.twinSnapshotMapper = twinSnapshotMapper;
    }

    /**
     * Backward-compatible constructor for existing tests.
     */
    public TelemetryServiceImpl(
            DeviceRepository deviceRepository,
            SensorReadingRepository sensorReadingRepository,
            EdgeNodeRepository edgeNodeRepository,
            RealtimeEventPublisher realtimeEventPublisher,
            AnomalyDetectionService anomalyDetectionService,
            ApplicationEventPublisher applicationEventPublisher
    ) {
        this(deviceRepository, sensorReadingRepository, edgeNodeRepository, realtimeEventPublisher, anomalyDetectionService, applicationEventPublisher, null);
    }

    public TelemetryServiceImpl(
            DeviceRepository deviceRepository,
            SensorReadingRepository sensorReadingRepository,
            EdgeNodeRepository edgeNodeRepository,
            RealtimeEventPublisher realtimeEventPublisher
    ) {
        this(deviceRepository, sensorReadingRepository, edgeNodeRepository, realtimeEventPublisher, null, null, null);
    }

    /** An unchanged value is still persisted once per this interval, as a keep-alive row. */
    static final Duration DUPLICATE_KEEPALIVE = Duration.ofMinutes(15);

    private final Map<String, OffsetDateTime> lastPersistedReadingAt = new ConcurrentHashMap<>();

    private static String readingKey(Device device, TelemetryPayload payload) {
        return device.getId() + "|" + payload.getMetricType();
    }

    boolean isDuplicateReading(Device device, TelemetryPayload payload, OffsetDateTime now) {
        if (device.getId() == null || device.getCurrentState() == null) {
            return false;
        }
        Object previous = device.getCurrentState().get(payload.getMetricType());
        if (previous == null) {
            return false;
        }
        try {
            if (new BigDecimal(previous.toString()).compareTo(payload.getValue()) != 0) {
                return false;
            }
        } catch (NumberFormatException e) {
            return false;
        }
        OffsetDateTime lastPersisted = lastPersistedReadingAt.get(readingKey(device, payload));
        // Unknown (e.g. right after a restart): treat as duplicate and start the keep-alive clock now.
        if (lastPersisted == null) {
            lastPersistedReadingAt.put(readingKey(device, payload), now);
            return true;
        }
        return Duration.between(lastPersisted, now).compareTo(DUPLICATE_KEEPALIVE) < 0;
    }

    private void markOnline(Device device, OffsetDateTime now) {
        device.setStatus(DeviceStatus.ONLINE);
        device.setLastSeen(now);
        deviceRepository.save(device);
        if (device.getNode() != null && device.getNode().getStatus() != EdgeNodeStatus.ONLINE) {
            device.getNode().setStatus(EdgeNodeStatus.ONLINE);
            edgeNodeRepository.save(device.getNode());
        }
    }

    @Override
    @Transactional(isolation = Isolation.READ_COMMITTED)
    public void processTelemetry(String topic, TelemetryPayload payload) {
        if (payload == null) {
            log.warn("Telemetry payload is null for topic: {}", topic);
            return;
        }

        normalizeSmokeFlag(payload);

        // 1. Resolve Device
        Optional<Device> deviceOpt = resolveDevice(topic, payload);
        if (deviceOpt.isEmpty()) {
            log.warn("Device not found for telemetry. Topic: {}, NodeId: {}, DeviceId: {}",
                    topic, payload.getNodeId(), payload.getDeviceId());
            return;
        }

        Device device = deviceOpt.get();

        // 2. Persist SensorReading
        if (payload.getValue() != null && payload.getMetricType() != null) {
            OffsetDateTime now = OffsetDateTime.now();

            // 2a. Skip a reading identical to the last known value (sensor heartbeats).
            //     Liveness and energy integration are still updated; one keep-alive row is
            //     stored every DUPLICATE_KEEPALIVE so charts never go stale.
            if (isDuplicateReading(device, payload, now)) {
                if (energyRollupService != null) {
                    energyRollupService.recordTelemetryReading(
                            device, payload.getMetricType(), payload.getValue(), payload.getUnit(), now);
                }
                markOnline(device, now);
                log.debug("Skipped duplicate SensorReading for device [{}] ({}): {}",
                        device.getName(), payload.getMetricType(), payload.getValue());
                return;
            }
            lastPersistedReadingAt.put(readingKey(device, payload), now);
            SensorReading reading = SensorReading.builder()
                    .device(device)
                    .metricType(payload.getMetricType())
                    .value(payload.getValue())
                    .unit(payload.getUnit() != null ? payload.getUnit() : "")
                    .recordedAt(now)
                    .build();

            SensorReading saved = sensorReadingRepository.save(reading);
            if (energyRollupService != null) {
                energyRollupService.recordTelemetryReading(
                        device, payload.getMetricType(), payload.getValue(), payload.getUnit(), now);
            }
            log.info("Saved SensorReading for device [{}] ({}): {} {}",
                    device.getName(), payload.getMetricType(), payload.getValue(), payload.getUnit());

            // 3. Update Device live current_state (merge without overwriting other metrics), status, and lastSeen
            Map<String, Object> currentState = device.getCurrentState() != null
                    ? new HashMap<>(device.getCurrentState())
                    : new HashMap<>();
            currentState.put(payload.getMetricType(), payload.getValue());
            device.setCurrentState(currentState);
            device.setStatus(DeviceStatus.ONLINE);
            device.setLastSeen(now);
            deviceRepository.save(device);

            // 4. Update EdgeNode status if present
            if (device.getNode() != null) {
                EdgeNode node = device.getNode();
                if (node.getStatus() != EdgeNodeStatus.ONLINE) {
                    node.setStatus(EdgeNodeStatus.ONLINE);
                    edgeNodeRepository.save(node);
                }
            }

            // 5. Publish Realtime STOMP event if assigned to a home
            if (device.getHome() != null && twinSnapshotMapper != null && applicationEventPublisher != null) {
                var sensorPayload = twinSnapshotMapper.sensor(saved);
                applicationEventPublisher.publishEvent(new SensorReadingUpdatedEvent(device.getHome().getId(), sensorPayload));
            } else {
                publishRealtimeEvent(device, payload, reading.getRecordedAt());
            }

            // 6. Trigger Anomaly Detection after transaction commit
            if (applicationEventPublisher != null) {
                Long readingId = saved != null ? saved.getId() : null;
                OffsetDateTime recordedAt = saved != null ? saved.getRecordedAt() : reading.getRecordedAt();
                applicationEventPublisher.publishEvent(new TelemetryAnomalyEvent(
                        readingId,
                        device.getId(),
                        payload.getMetricType(),
                        payload.getValue(),
                        recordedAt
                ));
            }
        }
    }

    /**
     * A digital MQ-2 (DO pin) reports smoke as 0/1, which would read as 0-1 ppm and never cross
     * the ppm threshold. shortcut: exact 0/1 is taken as a flag, since an analog ppm reading is
     * never exactly that; switch to a per-device "digital" setting if analog sensors start sending integers.
     */
    static void normalizeSmokeFlag(TelemetryPayload payload) {
        if (payload.getMetricType() == null || payload.getValue() == null) return;
        String m = payload.getMetricType().trim().toLowerCase();
        if (!m.equals("smoke") && !m.equals("smoke_sensor")) return;
        BigDecimal v = payload.getValue();
        if (v.compareTo(BigDecimal.ZERO) == 0 || v.compareTo(BigDecimal.ONE) == 0) {
            payload.setMetricType("smoke_detected");
            payload.setUnit("");
        }
    }

    /**
     * Isolated post-commit handler: triggers Tier-1 rule evaluation in REQUIRES_NEW.
     * Guaranteed never to fail or roll back telemetry ingestion.
     */
    @TransactionalEventListener(phase = TransactionPhase.AFTER_COMMIT, fallbackExecution = true)
    public void onSensorReadingCommitted(TelemetryAnomalyEvent event) {
        if (event == null || anomalyDetectionService == null) return;
        try {
            Device device = deviceRepository.findById(event.deviceId()).orElse(null);
            if (device != null) {
                anomalyDetectionService.evaluateReading(
                        device,
                        event.metricType(),
                        event.value(),
                        event.recordedAt(),
                        event.readingId()
                );
            }
        } catch (Exception ex) {
            log.error("Error in anomaly evaluation after commit for device {} (readingId: {}, metric: {}): {}", event.deviceId(), event.readingId(), event.metricType(), ex.getMessage(), ex);
        }
    }

    private Optional<Device> resolveDevice(String topic, TelemetryPayload payload) {
        String deviceIdStr = payload.getDeviceId();

        // Try lookup by UUID if deviceId is a valid UUID
        if (deviceIdStr != null && !deviceIdStr.isBlank()) {
            try {
                UUID deviceUuid = UUID.fromString(deviceIdStr);
                Optional<Device> byId = deviceRepository.findById(deviceUuid);
                if (byId.isPresent()) {
                    return byId;
                }
            } catch (IllegalArgumentException ignored) {
                // Not a UUID, fallback to lookup by nodeCode and device name
            }
        }

        // Lookup by nodeCode and device name/code (e.g., nodeId = "ESP32-001", deviceId = "LDR-01")
        if (payload.getNodeId() != null && deviceIdStr != null) {
            Optional<Device> byNodeAndName = deviceRepository.findByNodeCodeAndName(payload.getNodeId(), deviceIdStr);
            if (byNodeAndName.isPresent()) {
                return byNodeAndName;
            }
        }

        // Lookup by MQTT topic if mapped
        if (topic != null && !topic.isBlank()) {
            return deviceRepository.findByMqttTopic(topic);
        }

        return Optional.empty();
    }

    private void publishRealtimeEvent(Device device, TelemetryPayload payload, OffsetDateTime recordedAt) {
        try {
            UUID homeId = device.getHome() != null ? device.getHome().getId()
                    : (device.getRoom() != null && device.getRoom().getHome() != null ? device.getRoom().getHome().getId() : null);
            if (homeId != null) {
                UUID deviceId = device.getId();
                UUID roomId = device.getRoom() != null ? device.getRoom().getId() : null;

                Map<String, Object> eventData = new HashMap<>();
                eventData.put("sensorId", deviceId + ":" + payload.getMetricType());
                eventData.put("deviceId", deviceId.toString());
                eventData.put("roomId", roomId != null ? roomId.toString() : null);
                eventData.put("metricType", payload.getMetricType());
                eventData.put("latestValue", payload.getValue());
                eventData.put("unit", payload.getUnit() != null ? payload.getUnit() : "");
                eventData.put("observedAt", recordedAt.toString());
                eventData.put("healthStatus", "ACTIVE");
                // Legacy fields for backward compatibility
                eventData.put("deviceName", device.getName());
                eventData.put("value", payload.getValue());
                eventData.put("recordedAt", recordedAt.toString());

                RealtimeEvent<Map<String, Object>> event = RealtimeEvent.create(
                        RealtimeEventType.SENSOR_READING_UPDATED,
                        homeId,
                        deviceId,
                        eventData
                );

                // Run outside the DB transaction so WebSocketRealtimeTransport's repository lookups
                // cannot flush pending writes or mark the telemetry transaction rollback-only on error.
                if (TransactionSynchronizationManager.isSynchronizationActive()) {
                    TransactionSynchronizationManager.registerSynchronization(new TransactionSynchronization() {
                        @Override
                        public void afterCommit() {
                            try {
                                realtimeEventPublisher.publish(event);
                            } catch (Exception e) {
                                log.error("Failed to publish realtime telemetry event for device [{}]: {}", deviceId, e.getMessage());
                            }
                        }
                    });
                } else {
                    realtimeEventPublisher.publish(event);
                }
            }
        } catch (Exception e) {
            log.error("Failed to publish realtime telemetry event for device [{}]: {}", device.getId(), e.getMessage());
        }
    }
}
