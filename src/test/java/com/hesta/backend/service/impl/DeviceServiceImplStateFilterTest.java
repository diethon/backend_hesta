package com.hesta.backend.service.impl;

import org.junit.jupiter.api.Test;

import java.util.HashMap;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;

class DeviceServiceImplStateFilterTest {

    @Test
    void stripNonStateKeys_RemovesDiagnosticAndIdentityFields() {
        Map<String, Object> telemetry = new HashMap<>();
        telemetry.put("power", true);
        telemetry.put("brightness", 80);
        telemetry.put("uptime", 1234);
        telemetry.put("rssi", -61);
        telemetry.put("nodeId", "node-1");
        telemetry.put("deviceId", "dev-1");
        telemetry.put("deviceType", "LIGHT");
        telemetry.put("device", "living_room_light");
        telemetry.put("source", "BUTTON");

        Map<String, Object> cleaned = DeviceServiceImpl.stripNonStateKeys(telemetry);

        assertEquals(Map.of("power", true, "brightness", 80), cleaned);
    }

    @Test
    void stripNonStateKeys_HeartbeatsDifferingOnlyInUptimeCompareEqual() {
        Map<String, Object> first = new HashMap<>(Map.of("power", false, "uptime", 100, "rssi", -60));
        Map<String, Object> second = new HashMap<>(Map.of("power", false, "uptime", 130, "rssi", -64));

        assertEquals(DeviceServiceImpl.stripNonStateKeys(first), DeviceServiceImpl.stripNonStateKeys(second));
    }
}
