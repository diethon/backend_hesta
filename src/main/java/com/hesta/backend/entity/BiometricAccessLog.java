package com.hesta.backend.entity;

import com.hesta.backend.enums.BiometricMethod;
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

import java.time.OffsetDateTime;
import java.util.UUID;

/** One unlock attempt by fingerprint or face. */
@Entity
@Table(name = "biometric_access_logs")
@Getter
@Setter
@NoArgsConstructor
@AllArgsConstructor
@Builder
public class BiometricAccessLog {
    /** Results stored in {@link #result}. */
    public static final String UNLOCKED = "UNLOCKED";
    public static final String RECOGNIZED = "RECOGNIZED";
    public static final String REJECTED = "REJECTED";
    public static final String UNKNOWN_PERSON = "UNKNOWN_PERSON";
    public static final String LOCKOUT = "LOCKOUT";
    public static final String UNLOCK_FAILED = "UNLOCK_FAILED";

    @Id
    @GeneratedValue(strategy = GenerationType.UUID)
    private UUID id;

    @Column(name = "home_id", nullable = false)
    private UUID homeId;

    @Column(name = "device_id")
    private UUID deviceId;

    @Enumerated(EnumType.STRING)
    @Column(name = "method", nullable = false, length = 20)
    private BiometricMethod method;

    @Column(name = "result", nullable = false, length = 30)
    private String result;

    @Column(name = "fingerprint_id")
    private Integer fingerprintId;

    @Column(name = "face_profile_id")
    private UUID faceProfileId;

    @Column(name = "user_id")
    private UUID userId;

    @Column(name = "person_label", length = 100)
    private String personLabel;

    @Column(name = "confidence")
    private Double confidence;

    @Column(name = "detail", length = 255)
    private String detail;

    @CreationTimestamp
    @Column(name = "created_at", nullable = false, updatable = false)
    private OffsetDateTime createdAt;
}
