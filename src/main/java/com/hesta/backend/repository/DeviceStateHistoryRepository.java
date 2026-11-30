package com.hesta.backend.repository;

import com.hesta.backend.entity.DeviceStateHistory;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.jpa.repository.Modifying;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.query.Param;
import org.springframework.stereotype.Repository;
import org.springframework.transaction.annotation.Transactional;

import java.time.Instant;
import java.time.OffsetDateTime;
import java.util.List;
import java.util.UUID;

@Repository
public interface DeviceStateHistoryRepository extends JpaRepository<DeviceStateHistory, UUID> {
    interface EnergyHistoryRow {
        UUID getDeviceId();
        Instant getChangedAt();
        String getPreviousState();
        String getNewState();
    }

    // A nonempty previous state must still take precedence when none of its fields are used for energy.
    String ENERGY_HISTORY_COLUMNS = """
            SELECT h.device_id AS "deviceId", h.changed_at AS "changedAt",
              CASE WHEN jsonb_typeof(h.previous_state) = 'object' AND h.previous_state <> '{}' THEN
                COALESCE((SELECT CAST(jsonb_object_agg(field.key, field.value) AS text)
                          FROM jsonb_each(h.previous_state) field WHERE field.key IN (:stateKeys)), '{}')
              END AS "previousState",
              CASE WHEN jsonb_typeof(h.new_state) = 'object' THEN
                (SELECT CAST(jsonb_object_agg(field.key, field.value) AS text)
                 FROM jsonb_each(h.new_state) field WHERE field.key IN (:stateKeys))
              END AS "newState"
            """;

    @Query("SELECT h FROM DeviceStateHistory h WHERE h.device.id = :deviceId ORDER BY h.changedAt DESC LIMIT 200")
    List<DeviceStateHistory> findByDeviceIdOrderByChangedAtDesc(@Param("deviceId") UUID deviceId);

    @Query("SELECT h FROM DeviceStateHistory h WHERE h.device.id IN :deviceIds ORDER BY h.changedAt DESC LIMIT 500")
    List<DeviceStateHistory> findByDeviceIdInOrderByChangedAtDesc(@Param("deviceIds") List<UUID> deviceIds);

    @Query("SELECT h FROM DeviceStateHistory h WHERE h.device.id IN :deviceIds ORDER BY h.changedAt DESC")
    List<DeviceStateHistory> findRecentByDeviceIds(
            @Param("deviceIds") List<UUID> deviceIds,
            org.springframework.data.domain.Pageable pageable);

    List<DeviceStateHistory> findByDeviceIdAndChangedAtBetweenOrderByChangedAtAsc(
            UUID deviceId, OffsetDateTime from, OffsetDateTime to);

    java.util.Optional<DeviceStateHistory> findFirstByDeviceIdAndChangedAtLessThanOrderByChangedAtDesc(
            UUID deviceId, OffsetDateTime beforeTime);

    long countByDeviceId(UUID deviceId);

    java.util.Optional<DeviceStateHistory> findFirstByDeviceIdOrderByChangedAtDesc(UUID deviceId);

    @Query(value = ENERGY_HISTORY_COLUMNS + """
            FROM device_state_history h
            WHERE h.device_id IN (:deviceIds) AND h.changed_at BETWEEN :from AND :to
            ORDER BY h.changed_at, h.id
            """, nativeQuery = true)
    List<EnergyHistoryRow> findEnergySamplesInWindow(
            @Param("deviceIds") List<UUID> deviceIds,
            @Param("from") OffsetDateTime from,
            @Param("to") OffsetDateTime to,
            @Param("stateKeys") List<String> stateKeys);

    @Query(value = ENERGY_HISTORY_COLUMNS + """
            FROM devices d
            CROSS JOIN LATERAL (
              SELECT s.device_id, s.changed_at, s.previous_state, s.new_state
              FROM device_state_history s
              WHERE s.device_id = d.id AND s.changed_at < :beforeTime
              ORDER BY s.changed_at DESC, s.id DESC
              LIMIT 1
            ) h
            WHERE d.id IN (:deviceIds)
            """, nativeQuery = true)
    List<EnergyHistoryRow> findLatestEnergySamplesBefore(
            @Param("deviceIds") List<UUID> deviceIds,
            @Param("beforeTime") OffsetDateTime beforeTime,
            @Param("stateKeys") List<String> stateKeys);

    @Modifying
    @Transactional
    @Query("DELETE FROM DeviceStateHistory d WHERE d.changedAt < :cutoffDate")
    int deleteOlderThan(@Param("cutoffDate") OffsetDateTime cutoffDate);
}
