package com.hesta.backend.service;

import com.hesta.backend.dto.event.AnomalyRaisedEvent;
import com.hesta.backend.energy.EnergyPowerCalculator;
import com.hesta.backend.entity.Device;
import com.hesta.backend.entity.DeviceAnomaly;
import com.hesta.backend.entity.DeviceStateHistory;
import com.hesta.backend.enums.AnomalyStatus;
import com.hesta.backend.enums.AnomalyType;
import com.hesta.backend.enums.SeverityLevel;
import com.hesta.backend.repository.DeviceAnomalyRepository;
import com.hesta.backend.repository.DeviceStateHistoryRepository;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.context.ApplicationEventPublisher;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;

import java.time.Duration;
import java.time.OffsetDateTime;
import java.util.List;
import java.util.Optional;

/** Raises DEVICE_RUNTIME_EXCEEDED when an actuator (e.g. a water pump) stays ON longer than its limit. */
@Service
@RequiredArgsConstructor
@Slf4j
public class DeviceRuntimeAnomalyService {

    private static final List<AnomalyStatus> ACTIVE = List.of(AnomalyStatus.OPEN, AnomalyStatus.ACKNOWLEDGED);

    private final DeviceAnomalyRepository anomalyRepository;
    private final DeviceStateHistoryRepository historyRepository;
    private final ApplicationEventPublisher eventPublisher;

    @Transactional(propagation = Propagation.REQUIRES_NEW)
    public void checkDevice(Device device, Duration maxOn, OffsetDateTime now) {
        if (device.getHome() == null || !EnergyPowerCalculator.isStateOn(device, device.getCurrentState())) {
            return;
        }
        OffsetDateTime onSince = onSince(device, historyRepository.findByDeviceIdOrderByChangedAtDesc(device.getId()));
        if (onSince == null || Duration.between(onSince, now).compareTo(maxOn) <= 0) {
            return;
        }
        String runtime = Duration.between(onSince, now).toMinutes() + " phút";

        Optional<DeviceAnomaly> active = anomalyRepository.findByDeviceIdAndAnomalyTypeAndStatusIn(
                device.getId(), AnomalyType.DEVICE_RUNTIME_EXCEEDED, ACTIVE);
        if (active.isPresent()) {
            active.get().setLastSeenAt(now);
            active.get().setCurrentValue(runtime);
            anomalyRepository.save(active.get());
            return;
        }
        // The user already handled the alert during this same ON run: wait for the next run.
        if (anomalyRepository.existsByDeviceIdAndAnomalyTypeAndResolvedAtAfter(
                device.getId(), AnomalyType.DEVICE_RUNTIME_EXCEEDED, onSince)) {
            return;
        }

        DeviceAnomaly anomaly = DeviceAnomaly.builder()
                .home(device.getHome())
                .device(device)
                .anomalyType(AnomalyType.DEVICE_RUNTIME_EXCEEDED)
                .metric("runtime")
                .currentValue(runtime)
                .expectedRange("<= " + maxOn.toMinutes() + " phút")
                .severity(SeverityLevel.MEDIUM)
                .status(AnomalyStatus.OPEN)
                .source("RULE")
                .reason(String.format("Thiết bị %s đã bật liên tục %s (giới hạn %d phút, bật từ %s)",
                        device.getName(), runtime, maxOn.toMinutes(), onSince))
                .detectedAt(now)
                .lastSeenAt(now)
                .occurrenceCount(1)
                .build();
        try {
            DeviceAnomaly saved = anomalyRepository.saveAndFlush(anomaly);
            log.warn("Created DEVICE_RUNTIME_EXCEEDED anomaly {} for device {} ({})", saved.getId(), device.getId(), runtime);
            eventPublisher.publishEvent(new AnomalyRaisedEvent(
                    saved.getId(), device.getHome().getId(), device.getId(), device.getName(),
                    AnomalyType.DEVICE_RUNTIME_EXCEEDED, SeverityLevel.MEDIUM, "runtime",
                    saved.getCurrentValue(), saved.getExpectedRange(), false, saved.getDetectedAt()));
        } catch (DataIntegrityViolationException ex) {
            log.info("Concurrent instance already recorded DEVICE_RUNTIME_EXCEEDED for device {}", device.getId());
        }
    }

    @Transactional(propagation = Propagation.REQUIRES_NEW)
    public void resolveIfStopped(DeviceAnomaly anomaly, OffsetDateTime now) {
        Device device = anomaly.getDevice();
        if (device != null && !device.isDeleted() && EnergyPowerCalculator.isStateOn(device, device.getCurrentState())) {
            return;
        }
        anomaly.setStatus(AnomalyStatus.RESOLVED);
        anomaly.setResolvedAt(now);
        anomaly.setResolutionNote("Tự động khôi phục: thiết bị đã tắt");
        anomalyRepository.save(anomaly);
    }

    /** Start of the current ON run: the newest history row that switched the device from OFF to ON. */
    static OffsetDateTime onSince(Device device, List<DeviceStateHistory> newestFirst) {
        for (DeviceStateHistory h : newestFirst) {
            if (EnergyPowerCalculator.isStateOn(device, h.getNewState())
                    && !EnergyPowerCalculator.isStateOn(device, h.getPreviousState())) {
                return h.getChangedAt();
            }
        }
        return null; // turn-on not in the recent history window: unknown, never guess
    }
}
