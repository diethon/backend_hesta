package com.hesta.backend.service;

import com.hesta.backend.dto.request.DeviceUpdateRequest;
import com.hesta.backend.dto.response.DeviceResponse;

import java.util.List;
import java.util.UUID;

public interface DeviceService {

    List<DeviceResponse> getDevicesByHome(UUID userId, UUID homeId);

    List<DeviceResponse> getDevicesByRoom(UUID userId, UUID roomId);

    DeviceResponse getDeviceDetail(UUID userId, UUID deviceId);

    void updateDeviceStateFromMqtt(String nodeCode, String deviceIdStr, java.util.Map<String, Object> payload);

    DeviceResponse updateDeviceConfig(UUID userId, UUID deviceId, DeviceUpdateRequest request);

    /**
     * Ghim / bỏ ghim thiết bị vào mục "Thiết bị yêu thích" của RIÊNG người dùng này. Chỉ cần quyền xem thiết bị.
     */
    DeviceResponse setDeviceFavorite(UUID userId, UUID deviceId, boolean favorite);

    void removeDevice(UUID userId, UUID deviceId);

    List<com.hesta.backend.dto.response.DeviceStateHistoryResponse> getDeviceHistory(UUID userId, UUID deviceId);
    default List<com.hesta.backend.dto.response.HomeActivityItemResponse> getHomeRecentActivity(UUID userId, UUID homeId, int limit) {
        return java.util.Collections.emptyList();
    }
    byte[] exportDeviceHistoryCsv(UUID userId, UUID deviceId);
    byte[] exportHomeHistoryCsv(UUID userId, UUID homeId);
    byte[] exportDeviceHistoryExcel(UUID userId, UUID deviceId, java.time.OffsetDateTime from, java.time.OffsetDateTime to);

    com.hesta.backend.dto.response.HomeCapabilitiesResponse getHomeCapabilities(UUID userId, UUID homeId);
    com.hesta.backend.dto.response.DeviceCapabilityInfoResponse getDeviceCapabilities(UUID userId, UUID deviceId);

    /**
     * Xóa cache lịch sử trạng thái in-memory của thiết bị.
     */
    default void evictDeviceHistoryCache(UUID deviceId) {}
}
