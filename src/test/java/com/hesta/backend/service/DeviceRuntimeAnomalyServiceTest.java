package com.hesta.backend.service;

import com.hesta.backend.dto.event.AnomalyRaisedEvent;
import com.hesta.backend.entity.Device;
import com.hesta.backend.entity.DeviceAnomaly;
import com.hesta.backend.entity.DeviceStateHistory;
import com.hesta.backend.entity.Home;
import com.hesta.backend.entity.Room;
import com.hesta.backend.enums.AnomalyStatus;
import com.hesta.backend.enums.AnomalyType;
import com.hesta.backend.repository.DeviceAnomalyRepository;
import com.hesta.backend.repository.DeviceStateHistoryRepository;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.InjectMocks;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.context.ApplicationEventPublisher;

import java.time.Duration;
import java.time.OffsetDateTime;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.*;

@ExtendWith(MockitoExtension.class)
class DeviceRuntimeAnomalyServiceTest {

    @Mock DeviceAnomalyRepository anomalyRepository;
    @Mock DeviceStateHistoryRepository historyRepository;
    @Mock ApplicationEventPublisher eventPublisher;
    @InjectMocks DeviceRuntimeAnomalyService service;

    private final OffsetDateTime now = OffsetDateTime.now();
    private final Device pump = Device.builder()
            .id(UUID.randomUUID())
            .name("Máy bơm")
            .deviceType("WATER_PUMP")
            .currentState(new HashMap<>(Map.of("power", "ON")))
            .room(Room.builder().home(Home.builder().id(UUID.randomUUID()).build()).build())
            .build();

    private static DeviceStateHistory row(String prev, String next, OffsetDateTime at) {
        return DeviceStateHistory.builder()
                .previousState(prev == null ? null : Map.of("power", prev))
                .newState(Map.of("power", next))
                .changedAt(at)
                .build();
    }

    @Test
    void onSince_picksLatestOffToOnTransition() {
        OffsetDateTime turnedOn = now.minusMinutes(40);
        List<DeviceStateHistory> history = List.of(
                row("ON", "ON", now.minusMinutes(5)), // e.g. another field changed while running
                row("OFF", "ON", turnedOn),
                row("ON", "OFF", now.minusHours(2)),
                row(null, "ON", now.minusHours(3)));
        assertEquals(turnedOn, DeviceRuntimeAnomalyService.onSince(pump, history));
        assertNull(DeviceRuntimeAnomalyService.onSince(pump, List.of(row("ON", "ON", now))));
    }

    @Test
    void pumpOnTooLong_raisesAnomalyAndAlert() {
        when(historyRepository.findByDeviceIdOrderByChangedAtDesc(pump.getId()))
                .thenReturn(List.of(row("OFF", "ON", now.minusMinutes(45))));
        when(anomalyRepository.findByDeviceIdAndAnomalyTypeAndStatusIn(eq(pump.getId()), eq(AnomalyType.DEVICE_RUNTIME_EXCEEDED), any()))
                .thenReturn(Optional.empty());
        when(anomalyRepository.saveAndFlush(any(DeviceAnomaly.class))).thenAnswer(i -> i.getArgument(0));

        service.checkDevice(pump, Duration.ofMinutes(30), now);

        verify(eventPublisher).publishEvent(any(AnomalyRaisedEvent.class));
    }

    @Test
    void pumpWithinLimit_raisesNothing() {
        when(historyRepository.findByDeviceIdOrderByChangedAtDesc(pump.getId()))
                .thenReturn(List.of(row("OFF", "ON", now.minusMinutes(10))));

        service.checkDevice(pump, Duration.ofMinutes(30), now);

        verify(anomalyRepository, never()).saveAndFlush(any());
        verify(eventPublisher, never()).publishEvent(any());
    }

    @Test
    void alreadyResolvedDuringThisRun_isNotRaisedAgain() {
        OffsetDateTime turnedOn = now.minusMinutes(45);
        when(historyRepository.findByDeviceIdOrderByChangedAtDesc(pump.getId()))
                .thenReturn(List.of(row("OFF", "ON", turnedOn)));
        when(anomalyRepository.findByDeviceIdAndAnomalyTypeAndStatusIn(eq(pump.getId()), eq(AnomalyType.DEVICE_RUNTIME_EXCEEDED), any()))
                .thenReturn(Optional.empty());
        when(anomalyRepository.existsByDeviceIdAndAnomalyTypeAndResolvedAtAfter(pump.getId(), AnomalyType.DEVICE_RUNTIME_EXCEEDED, turnedOn))
                .thenReturn(true);

        service.checkDevice(pump, Duration.ofMinutes(30), now);

        verify(eventPublisher, never()).publishEvent(any());
    }

    @Test
    void pumpTurnedOff_autoResolves() {
        pump.setCurrentState(new HashMap<>(Map.of("power", "OFF")));
        DeviceAnomaly anomaly = DeviceAnomaly.builder().device(pump).status(AnomalyStatus.OPEN).build();

        service.resolveIfStopped(anomaly, now);

        assertEquals(AnomalyStatus.RESOLVED, anomaly.getStatus());
        verify(anomalyRepository).save(anomaly);
    }
}
