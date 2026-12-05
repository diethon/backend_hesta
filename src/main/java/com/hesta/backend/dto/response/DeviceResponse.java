package com.hesta.backend.dto.response;

import com.hesta.backend.entity.Device;
import com.hesta.backend.entity.Home;
import com.hesta.backend.entity.Room;
import com.hesta.backend.enums.AccessLevel;
import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;

import java.math.BigDecimal;
import java.time.OffsetDateTime;
import java.util.List;
import java.util.Map;
import java.util.UUID;

@Data
@Builder(toBuilder = true)
@NoArgsConstructor
@AllArgsConstructor
public class DeviceResponse {
    private UUID id;
    private UUID homeId;
    private UUID roomId;
    private String roomName;
    private UUID nodeId;
    private String nodeName;
    private String name;
    private String deviceType;
    private String model;
    private String serialNumber;
    private String mqttTopic;
    private String status;
    private Map<String, Object> currentState;
    private Map<String, Object> settings;
    @com.fasterxml.jackson.databind.annotation.JsonDeserialize(using = com.hesta.backend.entity.DeviceCapabilitiesDeserializer.class)
    private java.util.Map<String, java.util.List<String>> capabilities;
    private String icon;
    private String imageUrl;
    private UUID catalogId;
    private BigDecimal digitalTwinX;
    private BigDecimal digitalTwinY;
    private BigDecimal digitalTwinZ;
    private OffsetDateTime manualOverrideUntil;
    private Boolean manualOverrideActive;
    private AccessLevel accessLevel;
    private OffsetDateTime createdAt;
    private OffsetDateTime updatedAt;
    private OffsetDateTime lastSeen;
    /**
     * Whether the CURRENT user pinned this device (per-user, table user_favorite_devices).
     * Serialized as "isFavorite" (Lombok getter getIsFavorite). Null in responses not tied to a user
     * (e.g. realtime broadcasts to the whole home).
     */
    private Boolean isFavorite;

    public static DeviceResponse fromEntity(Device device) {
        if (device == null) {
            return null;
        }

        Room room = device.getRoom();
        Home home = device.getHome();

        return DeviceResponse.builder()
                .id(device.getId())
                .roomId(room != null ? room.getId() : null)
                .roomName(room != null ? room.getName() : null)
                .homeId(home != null ? home.getId() : null)
                .nodeId(device.getNode() != null ? device.getNode().getId() : null)
                .nodeName(device.getNode() != null ? device.getNode().getNodeCode() : null)
                .name(device.getName())
                .deviceType(device.getDeviceType())
                .model(device.getModel())
                .serialNumber(device.getSerialNumber())
                .mqttTopic(device.getMqttTopic())
                .status(device.getStatus() != null ? device.getStatus().name() : null)
                .currentState(device.getCurrentState())
                .settings(device.getSettings() != null ? device.getSettings() : java.util.Collections.emptyMap())
                .capabilities(device.getCapabilities())
                .icon(device.getIcon())
                .imageUrl(device.getImageUrl())
                .catalogId(device.getCatalog() != null ? device.getCatalog().getId() : null)
                .digitalTwinX(device.getDigitalTwinX())
                .digitalTwinY(device.getDigitalTwinY())
                .digitalTwinZ(device.getDigitalTwinZ())
                .createdAt(device.getCreatedAt())
                .updatedAt(device.getUpdatedAt())
                .lastSeen(device.getLastSeen() != null ? device.getLastSeen() : device.getUpdatedAt())                .build();
    }

}

