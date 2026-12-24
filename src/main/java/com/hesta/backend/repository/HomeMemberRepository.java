package com.hesta.backend.repository;

import com.hesta.backend.entity.HomeMember;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.query.Param;
import org.springframework.stereotype.Repository;

import java.util.List;
import java.util.Optional;
import java.util.UUID;

@Repository
public interface HomeMemberRepository extends JpaRepository<HomeMember, UUID> {
    List<HomeMember> findByHomeId(UUID homeId);
    List<HomeMember> findByUserId(UUID userId);
    List<HomeMember> findByUserIdOrderByJoinedAtDesc(UUID userId);
    Optional<HomeMember> findByHomeIdAndUserId(UUID homeId, UUID userId);

    // Authorization reads home and membership together: one DB round trip instead of two.
    @org.springframework.data.jpa.repository.EntityGraph(attributePaths = {"home"})
    Optional<HomeMember> findWithHomeByHomeIdAndUserId(UUID homeId, UUID userId);

    @org.springframework.data.jpa.repository.Lock(jakarta.persistence.LockModeType.PESSIMISTIC_WRITE)
    @Query("SELECT hm FROM HomeMember hm WHERE hm.home.id = :homeId AND hm.user.id = :userId")
    Optional<HomeMember> findByHomeIdAndUserIdForUpdate(@Param("homeId") UUID homeId, @Param("userId") UUID userId);

    List<HomeMember> findByHomeIdAndRoleAndStatusOrderByJoinedAtAsc(
            UUID homeId, com.hesta.backend.enums.HomeRole role, com.hesta.backend.enums.MemberStatus status);

    boolean existsByHomeIdAndUserId(UUID homeId, UUID userId);
    boolean existsByHomeIdAndUserIdAndRole(UUID homeId, UUID userId, com.hesta.backend.enums.HomeRole role);


    @Query("SELECT hm FROM HomeMember hm JOIN FETCH hm.user WHERE hm.home.id = :homeId")
    List<HomeMember> findByHomeIdWithUser(@Param("homeId") UUID homeId);

    @Query("SELECT hm FROM HomeMember hm JOIN FETCH hm.home WHERE hm.user.id = :userId ORDER BY hm.joinedAt DESC")
    List<HomeMember> findByUserIdWithHomeOrderByJoinedAtDesc(@Param("userId") UUID userId);
}
