package com.hesta.backend.service.impl;

import com.hesta.backend.dto.request.ScheduleRequest;
import com.hesta.backend.dto.response.ScheduleResponse;
import com.hesta.backend.entity.AutomationRule;
import com.hesta.backend.entity.AutomationSchedule;
import com.hesta.backend.entity.Scene;
import com.hesta.backend.entity.SceneSchedule;
import com.hesta.backend.enums.TriggerType;
import com.hesta.backend.exception.AppException;
import com.hesta.backend.exception.ErrorCode;
import com.hesta.backend.repository.AutomationRuleRepository;
import com.hesta.backend.repository.AutomationScheduleRepository;
import com.hesta.backend.repository.SceneRepository;
import com.hesta.backend.repository.SceneScheduleRepository;
import com.hesta.backend.service.HomeAuthorizationService;
import com.hesta.backend.service.MemberAccessContext;
import com.hesta.backend.enums.AccessScope;
import com.hesta.backend.service.ScheduleService;
import lombok.RequiredArgsConstructor;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.time.LocalTime;
import java.time.LocalDate;
import java.time.LocalDateTime;
import java.time.OffsetDateTime;
import java.time.ZoneId;
import java.util.Arrays;
import java.util.HashSet;
import java.util.List;
import java.util.UUID;

@Service
@RequiredArgsConstructor
public class ScheduleServiceImpl implements ScheduleService {
    private final HomeAuthorizationService authorization;
    private final SceneRepository scenes;
    private final SceneScheduleRepository sceneSchedules;
    private final AutomationRuleRepository rules;
    private final AutomationScheduleRepository ruleSchedules;

    @Value("${hesta.scheduler.zone:Asia/Ho_Chi_Minh}")
    private String zoneName;

    @Override
    @Transactional(readOnly = true)
    public List<ScheduleResponse> sceneSchedules(UUID userId, UUID homeId, UUID sceneId) {
        authorization.requireAccess(userId, homeId);
        scene(homeId, sceneId);
        return sceneSchedules.findAllBySceneIdOrderByScheduledTimeAsc(sceneId).stream()
                .map(this::response).toList();
    }

    @Override
    @Transactional
    public ScheduleResponse saveSceneSchedule(UUID userId, UUID homeId, UUID sceneId, UUID scheduleId, ScheduleRequest request) {
        authorization.requireSceneManagement(userId, homeId);
        Scene scene = scene(homeId, sceneId);
        Short[] days = validate(request);
        SceneSchedule schedule = scheduleId == null ? SceneSchedule.builder().scene(scene).build()
                : sceneSchedules.findById(scheduleId).filter(item -> item.getScene().getId().equals(sceneId))
                .orElseThrow(() -> new AppException(ErrorCode.SCENE_SCHEDULE_NOT_FOUND));
        LocalTime time = request.getScheduledTime().withNano(0);
        rejectOverlap(time, days, sceneSchedules.findAllBySceneIdOrderByScheduledTimeAsc(sceneId).stream()
                .filter(other -> !other.getId().equals(scheduleId))
                .map(other -> new Slot(other.getScheduledTime(), other.getRepeatDays())).toList());
        schedule.setScheduledTime(time);
        schedule.setRepeatDays(days);
        schedule.setActive(request.getActive());
        return response(sceneSchedules.save(schedule));
    }

    @Override
    @Transactional
    public void deleteSceneSchedule(UUID userId, UUID homeId, UUID sceneId, UUID scheduleId) {
        authorization.requireSceneManagement(userId, homeId);
        scene(homeId, sceneId);
        SceneSchedule schedule = sceneSchedules.findById(scheduleId)
                .filter(item -> item.getScene().getId().equals(sceneId))
                .orElseThrow(() -> new AppException(ErrorCode.SCENE_SCHEDULE_NOT_FOUND));
        sceneSchedules.delete(schedule);
    }

    @Override
    @Transactional(readOnly = true)
    public List<ScheduleResponse> ruleSchedules(UUID userId, UUID homeId, UUID ruleId) {
        authorization.requireAccess(userId, homeId);
        MemberAccessContext ctx = authorization.loadAccessContext(homeId, userId);
        if (!ctx.isOwner() && ctx.scope() == AccessScope.CUSTOM) {
            throw new AppException(ErrorCode.UNAUTHORIZED);
        }
        rule(homeId, ruleId);
        return ruleSchedules.findAllByRuleIdOrderByScheduledTimeAsc(ruleId).stream()
                .map(this::response).toList();
    }

    @Override
    @Transactional
    public ScheduleResponse saveRuleSchedule(UUID userId, UUID homeId, UUID ruleId, UUID scheduleId, ScheduleRequest request) {
        authorization.requireSceneManagement(userId, homeId);
        MemberAccessContext ctx = authorization.loadAccessContext(homeId, userId);
        if (!ctx.isOwner() && ctx.scope() == AccessScope.CUSTOM) {
            throw new AppException(ErrorCode.UNAUTHORIZED);
        }
        AutomationRule rule = rule(homeId, ruleId);
        if (rule.getTriggerType() != TriggerType.SCHEDULE) throw new AppException(ErrorCode.AUTOMATION_TRIGGER_INVALID);
        Short[] days = validate(request);
        AutomationSchedule schedule = scheduleId == null ? AutomationSchedule.builder().rule(rule).build()
                : ruleSchedules.findById(scheduleId).filter(item -> item.getRule().getId().equals(ruleId))
                .orElseThrow(() -> new AppException(ErrorCode.SCENE_SCHEDULE_NOT_FOUND));
        if (!request.getActive()) requireAnotherActiveTime(schedule);
        LocalTime time = request.getScheduledTime().withNano(0);
        rejectOverlap(time, days, ruleSchedules.findAllByRuleIdOrderByScheduledTimeAsc(ruleId).stream()
                .filter(other -> !other.getId().equals(scheduleId))
                .map(other -> new Slot(other.getScheduledTime(), other.getRepeatDays())).toList());
        schedule.setScheduledTime(time);
        schedule.setRepeatDays(days);
        schedule.setActive(request.getActive());
        return response(ruleSchedules.save(schedule));
    }

    @Override
    @Transactional
    public void deleteRuleSchedule(UUID userId, UUID homeId, UUID ruleId, UUID scheduleId) {
        authorization.requireSceneManagement(userId, homeId);
        MemberAccessContext ctx = authorization.loadAccessContext(homeId, userId);
        if (!ctx.isOwner() && ctx.scope() == AccessScope.CUSTOM) {
            throw new AppException(ErrorCode.UNAUTHORIZED);
        }
        rule(homeId, ruleId);
        AutomationSchedule schedule = ruleSchedules.findById(scheduleId)
                .filter(item -> item.getRule().getId().equals(ruleId))
                .orElseThrow(() -> new AppException(ErrorCode.SCENE_SCHEDULE_NOT_FOUND));
        requireAnotherActiveTime(schedule);
        ruleSchedules.delete(schedule);
    }

    /** A SCHEDULE rule keeps at least one active time; to pause it the user turns the rule off. */
    private void requireAnotherActiveTime(AutomationSchedule schedule) {
        if (schedule.getId() != null && schedule.isActive()
                && ruleSchedules.countByRuleIdAndActiveTrue(schedule.getRule().getId()) <= 1) {
            throw new AppException(ErrorCode.AUTOMATION_SCHEDULE_REQUIRED);
        }
    }

    @Override
    @Transactional
    public void syncRuleSchedules(AutomationRule rule, List<ScheduleRequest> requests) {
        if (rule.getTriggerType() != TriggerType.SCHEDULE && !requests.isEmpty()) {
            throw new AppException(ErrorCode.AUTOMATION_TRIGGER_INVALID);
        }
        List<AutomationSchedule> existing = ruleSchedules.findAllByRuleIdOrderByScheduledTimeAsc(rule.getId());
        java.util.Set<UUID> kept = new HashSet<>();
        List<Slot> accepted = new java.util.ArrayList<>();
        for (ScheduleRequest request : requests) {
            Short[] days = validate(request);
            LocalTime time = request.getScheduledTime().withNano(0);
            rejectOverlap(time, days, accepted);
            accepted.add(new Slot(time, days));
            AutomationSchedule schedule = request.getId() == null ? AutomationSchedule.builder().rule(rule).build()
                    : existing.stream().filter(item -> item.getId().equals(request.getId())).findFirst()
                    .orElseThrow(() -> new AppException(ErrorCode.SCENE_SCHEDULE_NOT_FOUND));
            if (schedule.getId() != null && !kept.add(schedule.getId())) throw new AppException(ErrorCode.SCENE_SCHEDULE_INVALID);
            schedule.setScheduledTime(time);
            schedule.setRepeatDays(days);
            schedule.setActive(request.getActive());
            ruleSchedules.save(schedule);
        }
        existing.stream().filter(item -> !kept.contains(item.getId())).forEach(ruleSchedules::delete);
        ruleSchedules.flush(); // the caller counts active times right after
    }

    private record Slot(LocalTime time, Short[] days) {}

    /** Two times of one scene/rule must not fire at the same second on a shared day (no days = every day). */
    private static void rejectOverlap(LocalTime time, Short[] days, List<Slot> others) {
        for (Slot other : others) {
            if (!other.time().withNano(0).equals(time)) continue;
            if (days.length == 0 || other.days() == null || other.days().length == 0
                    || Arrays.stream(days).anyMatch(Arrays.asList(other.days())::contains)) {
                throw new AppException(ErrorCode.SCHEDULE_TIME_DUPLICATE);
            }
        }
    }

    private Scene scene(UUID homeId, UUID sceneId) {
        return scenes.findByIdAndHomeId(sceneId, homeId)
                .orElseThrow(() -> new AppException(ErrorCode.SCENE_NOT_FOUND));
    }

    private AutomationRule rule(UUID homeId, UUID ruleId) {
        return rules.findByIdAndHomeId(ruleId, homeId)
                .orElseThrow(() -> new AppException(ErrorCode.AUTOMATION_RULE_NOT_FOUND));
    }

    private Short[] validate(ScheduleRequest request) {
        if (request == null || request.getScheduledTime() == null || request.getRepeatDays() == null
                || request.getActive() == null || request.getRepeatDays().size() > 7
                || request.getRepeatDays().stream().anyMatch(day -> day == null || day < 1 || day > 7)
                || new HashSet<>(request.getRepeatDays()).size() != request.getRepeatDays().size()) {
            throw new AppException(ErrorCode.SCENE_SCHEDULE_INVALID);
        }
        return request.getRepeatDays().toArray(Short[]::new);
    }

    private ScheduleResponse response(SceneSchedule item) {
        return build(item.getId(), item.getScheduledTime(), item.getRepeatDays(), item.isActive());
    }

    private ScheduleResponse response(AutomationSchedule item) {
        return build(item.getId(), item.getScheduledTime(), item.getRepeatDays(), item.isActive());
    }

    private ScheduleResponse build(UUID id, LocalTime time, Short[] days, boolean active) {
        return ScheduleResponse.builder().id(id).scheduledTime(time)
                .repeatDays(Arrays.asList(days)).active(active)
                .nextRunAt(active ? nextRun(time, days) : null).build();
    }

    private OffsetDateTime nextRun(LocalTime time, Short[] days) {
        ZoneId zone = ZoneId.of(zoneName);
        LocalDateTime now = LocalDateTime.now(zone);
        for (int offset = 0; offset <= 7; offset++) {
            LocalDate date = now.toLocalDate().plusDays(offset);
            LocalDateTime candidate = date.atTime(time);
            if ((days.length == 0 || Arrays.asList(days).contains((short) date.getDayOfWeek().getValue()))
                    && candidate.isAfter(now)) return candidate.atZone(zone).toOffsetDateTime();
        }
        return null;
    }
}
