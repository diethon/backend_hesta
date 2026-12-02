package com.hesta.backend.service;

import java.util.Map;
import java.util.UUID;

/**
 * Sự kiện từ HestaSmartHomePcService (agent Windows trên máy tính của con), nhận qua MQTT
 * {@code hesta/nodes/{node}/devices/{deviceId}/event} với {@code "source": "PC_AGENT"}.
 * Mỗi sự kiện được chuyển thành thông báo cho các thành viên trong nhà xem được máy tính đó.
 */
public interface ComputerAgentEventService {

    /** Loại sự kiện agent gửi trong trường {@code type}. */
    String PC_ON = "PC_ON";
    String LIMIT_WARNING = "LIMIT_WARNING";
    String DAILY_LIMIT = "DAILY_LIMIT";
    String CURFEW = "CURFEW";
    String UNINSTALL = "UNINSTALL";

    void handleAgentEvent(UUID deviceId, Map<String, Object> event);
}
