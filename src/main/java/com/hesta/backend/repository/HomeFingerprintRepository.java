package com.hesta.backend.repository;

import com.hesta.backend.entity.HomeFingerprint;
import com.hesta.backend.enums.FingerprintStatus;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.stereotype.Repository;

import java.util.Collection;
import java.util.List;
import java.util.Optional;
import java.util.UUID;

@Repository
public interface HomeFingerprintRepository extends JpaRepository<HomeFingerprint, UUID> {
    List<HomeFingerprint> findByHomeIdOrderByCreatedAtAsc(UUID homeId);

    Optional<HomeFingerprint> findByIdAndHomeId(UUID id, UUID homeId);

    List<HomeFingerprint> findByDeviceIdAndStatusIn(UUID deviceId, Collection<FingerprintStatus> statuses);

    Optional<HomeFingerprint> findFirstByDeviceIdAndFingerprintIdAndStatusIn(
            UUID deviceId, Integer fingerprintId, Collection<FingerprintStatus> statuses);

    List<HomeFingerprint> findByDeviceIdAndStatus(UUID deviceId, FingerprintStatus status);
}
