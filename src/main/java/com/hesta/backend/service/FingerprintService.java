package com.hesta.backend.service;

import com.hesta.backend.dto.request.FingerprintEnrollRequest;
import com.hesta.backend.dto.request.FingerprintSyncRequest;
import com.hesta.backend.dto.request.FingerprintUpdateRequest;
import com.hesta.backend.dto.response.FingerprintResponse;

import java.util.List;
import java.util.Map;
import java.util.UUID;

/**
 * Fingerprints stored in the AS608 sensor of door nodes. Enrollment is driven from the app:
 * the backend reserves a sensor slot, sends FP_ENROLL to the door and follows the progress events
 * the node publishes on hesta/nodes/{node}/devices/{door}/event.
 */
public interface FingerprintService {
    List<FingerprintResponse> list(UUID userId, UUID homeId);

    FingerprintResponse get(UUID userId, UUID homeId, UUID fingerprintId);

    FingerprintResponse startEnrollment(UUID userId, UUID homeId, FingerprintEnrollRequest request);

    FingerprintResponse cancelEnrollment(UUID userId, UUID homeId, UUID fingerprintId);

    FingerprintResponse update(UUID userId, UUID homeId, UUID fingerprintId, FingerprintUpdateRequest request);

    void delete(UUID userId, UUID homeId, UUID fingerprintId);

    /** Ask the node for the slots stored in its sensor; the LIST event then reconciles the table. */
    void sync(UUID userId, UUID homeId, FingerprintSyncRequest request);

    /** A FINGERPRINT event published by a door node (enroll progress, unlock, delete, list...). */
    void handleNodeEvent(UUID deviceId, Map<String, Object> event);
}
