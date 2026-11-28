package com.hesta.backend.repository;

import com.hesta.backend.entity.HomeGestureBinding;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.stereotype.Repository;

import java.util.List;
import java.util.Optional;
import java.util.UUID;

@Repository
public interface HomeGestureBindingRepository extends JpaRepository<HomeGestureBinding, UUID> {
    List<HomeGestureBinding> findByHomeId(UUID homeId);

    Optional<HomeGestureBinding> findByHomeIdAndContext(UUID homeId, String context);

    void deleteByHomeIdAndContext(UUID homeId, String context);

    void deleteByHomeId(UUID homeId);
}
