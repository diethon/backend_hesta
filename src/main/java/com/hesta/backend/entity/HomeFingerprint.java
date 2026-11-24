package com.hesta.backend.entity;

import com.hesta.backend.enums.FingerprintStatus;
import jakarta.persistence.Column;
import jakarta.persistence.Entity;
import jakarta.persistence.EnumType;
import jakarta.persistence.Enumerated;
import jakarta.persistence.GeneratedValue;
import jakarta.persistence.GenerationType;
import jakarta.persistence.Id;
import jakarta.persistence.Table;
import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Getter;
import lombok.NoArgsConstructor;
import lombok.Setter;
import org.hibernate.annotations.CreationTimestamp;
import org.hibernate.annotations.UpdateTimestamp;

import java.time.OffsetDateTime;
import java.util.UUID;

/** A fingerprint slot of the AS608 sensor on a door node (the template stays inside the sensor). */
@Entity
@Table(name = "home_fingerprints")
@Getter
@Setter
@NoArgsConstructor
@AllArgsConstructor
@Builder
public class HomeFingerprint {
    @Id
    @GeneratedValue(strategy = GenerationType.UUID)
    private UUID id;

    @Column(name = "home_id", nullable = false)
    private UUID homeId;

    /** Door device whose node hosts the sensor. */
    @Column(name = "device_id", nullable = false)
    private UUID deviceId;

    /** Slot inside the sensor (1..capacity-1). */
    @Column(name = "fingerprint_id", nullable = false)
    private Integer fingerprintId;

    /** Home member the finger belongs to (optional). */
    @Column(name = "user_id")
    private UUID userId;

    @Column(name = "label", nullable = false, length = 100)
    private String label;

    @Enumerated(EnumType.STRING)
    @Column(name = "status", nullable = false, length = 20)
    private FingerprintStatus status;

    /** Last enrollment step reported by the node (PLACE_FINGER_1, REMOVE_FINGER, PLACE_FINGER_2, DONE...). */
    @Column(name = "progress_step", length = 40)
    private String progressStep;

    @Column(name = "message", length = 255)
    private String message;

    @Column(name = "created_by")
    private UUID createdBy;

    @Column(name = "last_used_at")
    private OffsetDateTime lastUsedAt;

    @CreationTimestamp
    @Column(name = "created_at", nullable = false, updatable = false)
    private OffsetDateTime createdAt;

    @UpdateTimestamp
    @Column(name = "updated_at", nullable = false)
    private OffsetDateTime updatedAt;
}
