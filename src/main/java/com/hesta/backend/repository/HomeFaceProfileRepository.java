package com.hesta.backend.repository;

import com.hesta.backend.entity.HomeFaceProfile;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.stereotype.Repository;

import java.util.List;
import java.util.Optional;
import java.util.UUID;

@Repository
public interface HomeFaceProfileRepository extends JpaRepository<HomeFaceProfile, UUID> {
    List<HomeFaceProfile> findByHomeIdOrderByCreatedAtAsc(UUID homeId);

    Optional<HomeFaceProfile> findByIdAndHomeId(UUID id, UUID homeId);
}
