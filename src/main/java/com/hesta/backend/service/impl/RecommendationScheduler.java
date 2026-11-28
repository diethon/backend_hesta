package com.hesta.backend.service.impl;

import com.hesta.backend.dto.command.NotificationEvent;
import com.hesta.backend.dto.response.MlModelStatusResponse;
import com.hesta.backend.dto.response.RecommendationResponse;
import com.hesta.backend.entity.Home;
import com.hesta.backend.entity.HomeMember;
import com.hesta.backend.enums.HomeRole;
import com.hesta.backend.enums.MemberStatus;
import com.hesta.backend.enums.NotificationPriority;
import com.hesta.backend.enums.NotificationType;
import com.hesta.backend.repository.BehaviorEventRepository;
import com.hesta.backend.repository.HomeMemberRepository;
import com.hesta.backend.repository.HomeRepository;
import com.hesta.backend.service.MlServiceClient;
import com.hesta.backend.service.NotificationService;
import com.hesta.backend.service.RecommendationService;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

import java.time.LocalDate;
import java.time.OffsetDateTime;
import java.util.List;
import java.util.UUID;

@Component
@ConditionalOnProperty(name = "hesta.recommendation.scheduler.enabled", havingValue = "true", matchIfMissing = true)
@Slf4j
@RequiredArgsConstructor
public class RecommendationScheduler {

    private final HomeRepository homeRepository;
    private final HomeMemberRepository homeMemberRepository;
    private final RecommendationService recommendationService;
    private final MlServiceClient mlServiceClient;
    private final BehaviorEventRepository behaviorEventRepository;
    private final JdbcTemplate jdbcTemplate;

    @Autowired(required = false)
    private NotificationService notificationService;

    // Claims use the same local date as the cron zone, not the JVM default zone.
    @Value("${hesta.scheduler.zone:Asia/Ho_Chi_Minh}")
    private String zoneName = "Asia/Ho_Chi_Minh";

    @Value("${hesta.recommendation.auto-generate.enabled:true}")
    private boolean autoGenerateEnabled;

    @Value("${hesta.recommendation.auto-generate.lookback-days:30}")
    private int lookbackDays;

    @Value("${hesta.recommendation.auto-retrain.enabled:true}")
    private boolean autoRetrainEnabled;

    // Device actions of one home in the last 7 days (was every event of every home, so it always passed).
    @Value("${hesta.recommendation.auto-retrain.min-new-events:20}")
    private int minNewEvents;

    /**
     * Tự động quét và sinh các gợi ý thói quen thông minh (Recommendation) chạy nền ở giờ thấp điểm.
     * Mặc định chạy lúc 02:00 sáng hàng ngày.
     */
    @Scheduled(cron = "${hesta.recommendation.auto-generate.cron:0 0 2-5 * * ?}", zone = "${hesta.scheduler.zone:Asia/Ho_Chi_Minh}")
    public void runAutoGenerate() {
        if (!autoGenerateEnabled) {
            log.debug("Auto-generation of recommendations is disabled by configuration");
            return;
        }

        // Claims are taken per home, so with the ML service down a home would lose today's run;
        // skip instead and let the next hourly run (cron 2-5h) retry.
        if (mlUnavailable()) {
            log.warn("ML service unavailable, recommendation generation postponed to the next run");
            return;
        }

        log.info("Starting background scheduled recommendation generation...");
        LocalDate today = LocalDate.now(java.time.ZoneId.of(zoneName));
        forEachHome(home -> {
            if (!claim("REC_GENERATE", home.getId(), today)) {
                log.debug("Recommendation generation for home {} already claimed by another node today", home.getId());
                return;
            }

            try {
                trainIfNoModel(home);
                OffsetDateTime to = OffsetDateTime.now();
                OffsetDateTime from = to.minusDays(lookbackDays);
                List<RecommendationResponse> created = recommendationService.generateForSystem(home.getId(), from, to);

                if (!created.isEmpty()) {
                    log.info("Generated {} new automation recommendations for home [{}]", created.size(), home.getName());
                    notifyHomeOwner(home, created.size());
                } else {
                    log.debug("No new eligible recommendations generated for home [{}]", home.getName());
                }
            } catch (Exception ex) {
                log.error("Failed to generate recommendations for home {}", home.getId(), ex);
            }
        });
        log.info("Background scheduled recommendation generation completed.");
    }

    /**
     * A home without a model gets one the night its data becomes enough, instead of waiting for the weekly
     * retrain. A home that is still short of data is rejected by the ML service before any model is built.
     */
    private void trainIfNoModel(Home home) {
        MlModelStatusResponse current = mlServiceClient.getModelStatus(home.getId());
        if (current == null || !"COLD_START".equals(current.getStatus())) return;
        MlModelStatusResponse trained = mlServiceClient.triggerRetraining(home.getId());
        if (trained != null && "READY".equals(trained.getStatus())) {
            log.info("First habit model {} trained for home [{}]", trained.getVersion(), home.getName());
        }
    }

    /**
     * Tự động tái huấn luyện mô hình ML định kỳ hàng tuần có kiểm định an toàn (Champion - Challenger).
     * Mặc định chạy lúc 03:00 sáng Chủ Nhật hàng tuần.
     */
    @Scheduled(cron = "${hesta.recommendation.auto-retrain.cron:0 0 3 * * SUN}", zone = "${hesta.scheduler.zone:Asia/Ho_Chi_Minh}")
    public void runAutoRetrain() {
        if (!autoRetrainEnabled) {
            log.debug("Auto-retraining is disabled by configuration");
            return;
        }

        // Same reason as generation: a claimed home would otherwise lose a whole week.
        if (mlUnavailable()) {
            log.warn("ML service unavailable, weekly retraining skipped");
            return;
        }

        log.info("Evaluating auto-retraining criteria for ML habit models...");
        LocalDate today = LocalDate.now(java.time.ZoneId.of(zoneName));
        OffsetDateTime oneWeekAgo = OffsetDateTime.now().minusDays(7);
        // One home per request: training every home in a single call outgrows the ML timeout.
        forEachHome(home -> {
            if (!claim("REC_RETRAIN", home.getId(), today)) return;
            try {
                long newActions = behaviorEventRepository.countByHomeIdAndEventTypeAndOccurredAtAfter(
                        home.getId(), "DEVICE_ACTION", oneWeekAgo);
                if (newActions < minNewEvents) {
                    log.debug("Skipping retraining of home {}: {} device actions in 7 days (minimum {})",
                            home.getId(), newActions, minNewEvents);
                    return;
                }
                MlModelStatusResponse status = mlServiceClient.triggerRetraining(home.getId());
                log.info("Retrained home [{}]: status {}, version {}", home.getName(), status.getStatus(), status.getVersion());
            } catch (Exception ex) {
                log.error("Auto-retraining failed for home {}", home.getId(), ex);
            }
        });
    }

    private boolean mlUnavailable() {
        MlModelStatusResponse ml = mlServiceClient.getModelStatus(null);
        return ml != null && "UNAVAILABLE".equals(ml.getStatus());
    }

    private void forEachHome(java.util.function.Consumer<Home> work) {
        org.springframework.data.domain.Pageable pageable = org.springframework.data.domain.PageRequest.of(0, 50);
        while (true) {
            org.springframework.data.domain.Page<Home> page = homeRepository.findAll(pageable);
            page.getContent().forEach(work);
            if (!page.hasNext()) break;
            pageable = page.nextPageable();
        }
    }

    private void notifyHomeOwner(Home home, int count) {
        if (notificationService == null) return;

        try {
            List<HomeMember> members = homeMemberRepository.findByHomeIdWithUser(home.getId());
            HomeMember targetMember = members.stream()
                    .filter(m -> m.getStatus() == MemberStatus.ACTIVE && m.getRole() == HomeRole.OWNER)
                    .findFirst()
                    .orElseGet(() -> members.stream()
                            .filter(m -> m.getStatus() == MemberStatus.ACTIVE)
                            .findFirst()
                            .orElse(null));

            if (targetMember != null && targetMember.getUser() != null) {
                notificationService.create(new NotificationEvent(
                        targetMember.getUser().getId(),
                        home.getId(),
                        NotificationType.AUTOMATION,
                        "Gợi ý tự động hóa mới",
                        String.format("HESTA vừa nhận diện được %d thói quen sinh hoạt mới của gia đình bạn. Hãy xem và kích hoạt nhé!", count),
                        NotificationPriority.MEDIUM
                ));
                log.info("Sent recommendation notification to user {} for home {}",
                        targetMember.getUser().getId(), home.getId());
            }
        } catch (Exception ex) {
            log.warn("Could not dispatch notification for new recommendations in home {}: {}", home.getId(), ex.getMessage());
        }
    }

    private boolean claim(String type, UUID scheduleId, LocalDate date) {
        try {
            return jdbcTemplate.update(
                    "INSERT INTO scheduled_run_claims (schedule_type, schedule_id, local_date) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                    type, scheduleId, date) == 1;
        } catch (Exception ex) {
            log.error("Claim check DB error for type {} id {} — skipping execution to avoid duplicate runs: {}", type, scheduleId, ex.getMessage());
            return false; // Safe default: skip rather than risk duplicate execution across nodes
        }
    }
}
