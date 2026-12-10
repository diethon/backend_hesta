package com.hesta.backend.job;

import com.hesta.backend.config.AnomalyDetectionProperties;
import com.hesta.backend.entity.Device;
import com.hesta.backend.entity.DeviceAnomaly;
import com.hesta.backend.enums.AnomalyStatus;
import com.hesta.backend.enums.AnomalyType;
import com.hesta.backend.repository.DeviceAnomalyRepository;
import com.hesta.backend.repository.DeviceRepository;
import com.hesta.backend.service.DeviceRuntimeAnomalyService;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

import java.time.Duration;
import java.time.OffsetDateTime;
import java.util.List;
import java.util.Map;

@Component
@RequiredArgsConstructor
@Slf4j
public class DeviceRuntimeMonitorScheduler {

    private final DeviceRepository deviceRepository;
    private final DeviceAnomalyRepository anomalyRepository;
    private final AnomalyDetectionProperties properties;
    private final DeviceRuntimeAnomalyService runtimeService;

    @Scheduled(fixedDelayString = "${hesta.anomaly.runtime-check-interval:60s}")
    public void monitorRuntime() {
        Map<String, Duration> limits = properties.getMaxOnDuration();
        if (!properties.isEnabled() || limits == null || limits.isEmpty()) {
            return;
        }
        OffsetDateTime now = OffsetDateTime.now();
        try {
            // Same candidate query as offline monitoring: live, claimed devices of the given types.
            List<Device> devices = deviceRepository.findCandidateSensorsForOfflineMonitoring(
                    limits.keySet(), now.minus(properties.getOfflineMaxAge()));
            for (Device device : devices) {
                Duration maxOn = limits.get(device.getDeviceType());
                if (maxOn == null) continue;
                try {
                    runtimeService.checkDevice(device, maxOn, now);
                } catch (Exception e) {
                    log.error("Runtime check failed for device {}", device.getId(), e);
                }
            }

            for (DeviceAnomaly anomaly : anomalyRepository.findActiveByTypeWithDevice(
                    AnomalyType.DEVICE_RUNTIME_EXCEEDED, List.of(AnomalyStatus.OPEN, AnomalyStatus.ACKNOWLEDGED))) {
                runtimeService.resolveIfStopped(anomaly, now);
            }
        } catch (Exception e) {
            log.error("Error executing DeviceRuntimeMonitorScheduler scan", e);
        }
    }
}
