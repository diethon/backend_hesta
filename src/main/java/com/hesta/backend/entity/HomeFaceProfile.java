package com.hesta.backend.entity;

import com.hesta.backend.enums.FaceProfileStatus;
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

/** A person registered for Face AI. The face video lives on the backend disk at {@link #samplePath}. */
@Entity
@Table(name = "home_face_profiles")
@Getter
@Setter
@NoArgsConstructor
@AllArgsConstructor
@Builder
public class HomeFaceProfile {
    @Id
    @GeneratedValue(strategy = GenerationType.UUID)
    private UUID id;

    @Column(name = "home_id", nullable = false)
    private UUID homeId;

    @Column(name = "user_id")
    private UUID userId;

    @Column(name = "display_name", nullable = false, length = 100)
    private String displayName;

    @Enumerated(EnumType.STRING)
    @Column(name = "status", nullable = false, length = 20)
    private FaceProfileStatus status;

    @Column(name = "unlock_enabled", nullable = false)
    @Builder.Default
    private boolean unlockEnabled = true;

    /** Door opened when this person is recognized (null = do not open any door). */
    @Column(name = "door_device_id")
    private UUID doorDeviceId;

    @Column(name = "sample_path", length = 500)
    private String samplePath;

    @Column(name = "sample_content_type", length = 100)
    private String sampleContentType;

    @Column(name = "sample_size_bytes")
    private Long sampleSizeBytes;

    /** Incremented on every new upload; the perception service trains a version once. */
    @Column(name = "sample_version", nullable = false)
    @Builder.Default
    private Integer sampleVersion = 1;

    @Column(name = "trained_version", nullable = false)
    @Builder.Default
    private Integer trainedVersion = 0;

    @Column(name = "samples_used")
    private Integer samplesUsed;

    @Column(name = "quality_score")
    private Double qualityScore;

    @Column(name = "training_message", length = 500)
    private String trainingMessage;

    @Column(name = "trained_at")
    private OffsetDateTime trainedAt;

    @Column(name = "last_seen_at")
    private OffsetDateTime lastSeenAt;

    @Column(name = "created_by")
    private UUID createdBy;

    @CreationTimestamp
    @Column(name = "created_at", nullable = false, updatable = false)
    private OffsetDateTime createdAt;

    @UpdateTimestamp
    @Column(name = "updated_at", nullable = false)
    private OffsetDateTime updatedAt;
}
