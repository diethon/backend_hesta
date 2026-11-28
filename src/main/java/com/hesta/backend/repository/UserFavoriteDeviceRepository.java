package com.hesta.backend.repository;

import com.hesta.backend.entity.UserFavoriteDevice;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.jpa.repository.Modifying;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.query.Param;
import org.springframework.stereotype.Repository;

import java.util.Set;
import java.util.UUID;

@Repository
public interface UserFavoriteDeviceRepository extends JpaRepository<UserFavoriteDevice, UUID> {

    @Query("SELECT f.device.id FROM UserFavoriteDevice f WHERE f.user.id = :userId")
    Set<UUID> findDeviceIdsByUserId(@Param("userId") UUID userId);

    boolean existsByUserIdAndDeviceId(UUID userId, UUID deviceId);

    @Modifying
    @Query("DELETE FROM UserFavoriteDevice f WHERE f.user.id = :userId AND f.device.id = :deviceId")
    int deleteByUserIdAndDeviceId(@Param("userId") UUID userId, @Param("deviceId") UUID deviceId);
}
