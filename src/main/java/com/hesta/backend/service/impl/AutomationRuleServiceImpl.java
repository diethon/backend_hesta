package com.hesta.backend.service.impl;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.hesta.backend.dto.request.*;
import com.hesta.backend.dto.response.*;
import com.hesta.backend.service.automation.RuleTiming;
import com.hesta.backend.entity.DeviceGroup;
import com.hesta.backend.entity.*;
import com.hesta.backend.enums.*;
import com.hesta.backend.exception.AppException;
import com.hesta.backend.exception.ErrorCode;
import com.hesta.backend.service.automation.RuleStepValidator;
import com.hesta.backend.repository.*;
import com.hesta.backend.service.AutomationRuleService;
import com.hesta.backend.service.HomeAuthorizationService;
import com.hesta.backend.service.ScheduleService;
import com.hesta.backend.service.automation.RuleMatcher;
import com.hesta.backend.service.automation.RuleTriggerGate;
import com.hesta.backend.service.execution.DeviceActionValues;
import com.hesta.backend.service.MemberAccessContext;
import com.hesta.backend.enums.AccessScope;
import lombok.RequiredArgsConstructor;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.util.*;

@Service
@RequiredArgsConstructor
public class AutomationRuleServiceImpl implements AutomationRuleService {
    private final HomeAuthorizationService homeAuthorizationService;
    private final com.hesta.backend.repository.DeviceGroupRepository groupRepository;
    private final AutomationRuleRepository ruleRepository;
    private final AutomationExecutionRepository executionRepository;
    private final DeviceRepository deviceRepository;
    private final SceneRepository sceneRepository;
    private final AutomationScheduleRepository scheduleRepository;
    private final RuleTriggerGate triggerGate;
    private final ObjectMapper objectMapper;
    private final ScheduleService scheduleService;

    private void checkAutomationAccess(UUID userId, UUID homeId) {
        homeAuthorizationService.requireAccess(userId, homeId);
        MemberAccessContext ctx = homeAuthorizationService.loadAccessContext(homeId, userId);
        if (ctx != null && !ctx.isOwner() && ctx.scope() == AccessScope.CUSTOM) {
            throw new AppException(ErrorCode.UNAUTHORIZED);
        }
    }

    @Override
    @Transactional
    public AutomationRuleResponse create(UUID userId, UUID homeId, CreateAutomationRuleRequest request) {
        checkAutomationAccess(userId, homeId);
        Home home = homeAuthorizationService.requireSceneManagement(userId, homeId);
        validateName(request.getName(), homeId, null);
        TriggerType triggerType = parseTrigger(request.getTriggerType());
        AutomationRule rule = AutomationRule.builder()
                .home(home).name(request.getName().trim()).description(normalize(request.getDescription()))
                .triggerType(triggerType).enabled(request.getEnabled())
                .holdSeconds(holdSeconds(request.getHoldSeconds(), triggerType)).build();
        replaceChildren(rule, request.getConditions(), request.getActions(), home);
        AutomationRule saved = ruleRepository.saveAndFlush(rule);
        saveSchedules(saved, request.getSchedules());
        return toResponse(saved);
    }

    @Override
    @Transactional(readOnly = true)
    public List<AutomationRuleResponse> getAll(UUID userId, UUID homeId) {
        checkAutomationAccess(userId, homeId);
        List<AutomationRule> rules = ruleRepository.findAllByHomeIdOrderByNameAsc(homeId);
        fetchActions(rules);
        // One query for every schedule rule's times instead of one per rule.
        List<UUID> scheduled = rules.stream().filter(r -> r.getTriggerType() == TriggerType.SCHEDULE).map(AutomationRule::getId).toList();
        Map<UUID, List<AutomationSchedule>> times = scheduled.isEmpty() ? Map.of()
                : scheduleRepository.findAllByRuleIdInOrderByScheduledTimeAsc(scheduled).stream()
                        .collect(java.util.stream.Collectors.groupingBy(s -> s.getRule().getId()));
        return rules.stream().map(rule -> toResponse(rule, times.getOrDefault(rule.getId(), List.of()))).toList();
    }

    @Override
    @Transactional(readOnly = true)
    public AutomationRuleResponse get(UUID userId, UUID homeId, UUID ruleId) {
        checkAutomationAccess(userId, homeId);
        return toResponse(find(ruleId, homeId));
    }

    @Override
    @Transactional
    public AutomationRuleResponse update(UUID userId, UUID homeId, UUID ruleId, UpdateAutomationRuleRequest request) {
        checkAutomationAccess(userId, homeId);
        Home home = homeAuthorizationService.requireSceneManagement(userId, homeId);
        AutomationRule rule = find(ruleId, homeId);
        validateName(request.getName(), homeId, ruleId);
        rule.setName(request.getName().trim());
        rule.setDescription(normalize(request.getDescription()));
        rule.setTriggerType(parseTrigger(request.getTriggerType()));
        rule.setEnabled(request.getEnabled());
        rule.setHoldSeconds(holdSeconds(request.getHoldSeconds(), rule.getTriggerType()));
        replaceChildren(rule, request.getConditions(), request.getActions(), home);
        if (rule.getTriggerType() != TriggerType.SCHEDULE) {
            // Schedules of a rule that is no longer SCHEDULE would fail on every tick.
            scheduleRepository.deleteAll(scheduleRepository.findAllByRuleIdOrderByScheduledTimeAsc(ruleId));
        }
        AutomationRule saved = ruleRepository.saveAndFlush(rule);
        saveSchedules(saved, request.getSchedules());
        triggerGate.forget(ruleId); // new conditions start from "not matched"
        return toResponse(saved);
    }

    @Override
    @Transactional
    public AutomationRuleResponse setEnabled(UUID userId, UUID homeId, UUID ruleId, boolean enabled) {
        checkAutomationAccess(userId, homeId);
        homeAuthorizationService.requireSceneManagement(userId, homeId);
        AutomationRule rule = find(ruleId, homeId);
        rule.setEnabled(enabled);
        triggerGate.forget(ruleId);
        return toResponse(ruleRepository.saveAndFlush(rule));
    }

    @Override
    @Transactional
    public void delete(UUID userId, UUID homeId, UUID ruleId) {
        checkAutomationAccess(userId, homeId);
        homeAuthorizationService.requireSceneManagement(userId, homeId);
        ruleRepository.delete(find(ruleId, homeId));
        triggerGate.forget(ruleId);
    }

    @Override
    @Transactional(readOnly = true)
    public List<AutomationExecutionResponse> getExecutions(UUID userId, UUID homeId, UUID ruleId) {
        checkAutomationAccess(userId, homeId);
        AutomationRule rule = find(ruleId, homeId);
        return executionRepository.findTop100ByRuleIdOrderByMatchedAtDesc(rule.getId()).stream()
                .map(AutomationRuleServiceImpl::toExecutionResponse).toList();
    }

    /**
     * {@code requests} is the rule's full list of times (null keeps the stored ones).
     * A SCHEDULE rule only runs at its times, so it must end up with at least one active time.
     */
    private void saveSchedules(AutomationRule rule, List<ScheduleRequest> requests) {
        if (requests != null) scheduleService.syncRuleSchedules(rule, requests);
        if (rule.getTriggerType() == TriggerType.SCHEDULE && scheduleRepository.countByRuleIdAndActiveTrue(rule.getId()) == 0) {
            throw new AppException(ErrorCode.AUTOMATION_SCHEDULE_REQUIRED);
        }
    }

    private void replaceChildren(AutomationRule rule, List<RuleConditionRequest> conditionRequests,
                                 List<RuleActionRequest> actionRequests, Home home) {
        if (conditionRequests == null || (conditionRequests.isEmpty() && rule.getTriggerType() != TriggerType.SCHEDULE)) {
            throw new AppException(ErrorCode.AUTOMATION_CONDITION_INVALID);
        }
        if (rule.getTriggerType() == TriggerType.SCHEDULE && !conditionRequests.isEmpty()) {
            throw new AppException(ErrorCode.AUTOMATION_CONDITION_INVALID);
        }
        if (rule.getTriggerType() != TriggerType.SCHEDULE && conditionRequests.stream()
                .allMatch(c -> c != null && c.getAttribute() != null && RuleMatcher.TIME_OF_DAY.equals(c.getAttribute().trim()))) {
            // Time of day is only checked when a device event arrives; a time-only rule would never run. Use SCHEDULE.
            throw new AppException(ErrorCode.AUTOMATION_CONDITION_INVALID);
        }
        if (!conditionRequests.isEmpty()) {
            validateOrders(conditionRequests.stream().map(RuleConditionRequest::getOrder).toList(), ErrorCode.AUTOMATION_CONDITION_INVALID);
        }
        validateOrders(actionRequests.stream().map(RuleActionRequest::getOrder).toList(), ErrorCode.AUTOMATION_ACTION_INVALID);
        Map<UUID, Device> devices = loadDevices(conditionRequests, actionRequests);
        Map<UUID, DeviceGroup> groups = loadGroups(conditionRequests, actionRequests, home);
        if (actionRequests.stream().allMatch(a -> a != null && RuleTiming.DELAY.equalsIgnoreCase(String.valueOf(a.getAction()).trim()))) {
            throw new AppException(ErrorCode.AUTOMATION_ACTION_INVALID); // a rule of only waits does nothing
        }

        List<RuleCondition> conditions = conditionRequests.stream()
                .sorted(Comparator.comparingInt(RuleConditionRequest::getOrder))
                .map(request -> buildCondition(rule, request, devices, groups, home)).toList();
        List<RuleAction> actions = actionRequests.stream()
                .sorted(Comparator.comparingInt(RuleActionRequest::getOrder))
                .map(request -> buildAction(rule, request, devices, groups, home)).toList();
        RuleStepValidator.validate(conditions, actions);

        rule.getConditions().clear();
        rule.getActions().clear();
        if (rule.getId() != null) {
            // Delete old rows before inserting replacement rows with the same order indexes.
            ruleRepository.saveAndFlush(rule);
        }
        rule.getConditions().addAll(conditions);
        rule.getActions().addAll(actions);
    }

    private RuleCondition buildCondition(AutomationRule rule, RuleConditionRequest request,
                                         Map<UUID, Device> devices, Map<UUID, DeviceGroup> groups, Home home) {
        if (request == null || request.getAttribute() == null || request.getAttribute().isBlank()
                || request.getExpectedValue() == null) {
            throw new AppException(ErrorCode.AUTOMATION_CONDITION_INVALID);
        }
        ConditionOperator operator = ConditionOperator.from(request.getOperator())
                .orElseThrow(() -> new AppException(ErrorCode.AUTOMATION_CONDITION_INVALID));
        LogicalOperator logicalOperator;
        try {
            logicalOperator = LogicalOperator.valueOf(request.getLogicalOperator().trim().toUpperCase(Locale.ROOT));
        } catch (RuntimeException exception) {
            throw new AppException(ErrorCode.AUTOMATION_CONDITION_INVALID);
        }
        Device device = request.getDeviceId() == null ? null : devices.get(request.getDeviceId());
        validateHome(device, home);
        DeviceGroup group = request.getGroupId() == null ? null : groups.get(request.getGroupId());
        if (device != null && group != null) throw new AppException(ErrorCode.AUTOMATION_CONDITION_INVALID);
        if (RuleMatcher.TIME_OF_DAY.equals(request.getAttribute().trim())
                && (device != null || group != null || !String.valueOf(request.getExpectedValue()).matches("([01]\\d|2[0-3]):[0-5]\\d"))) {
            // Engine compares "HH:mm" strings, so the expected value must be zero-padded.
            throw new AppException(ErrorCode.AUTOMATION_CONDITION_INVALID);
        }
        return RuleCondition.builder().rule(rule).device(device).group(group).attribute(request.getAttribute().trim())
                .operator(operator).expectedValue(objectMapper.valueToTree(request.getExpectedValue()))
                .logicalOperator(logicalOperator)
                .order(request.getOrder()).build();
    }

    private RuleAction buildAction(AutomationRule rule, RuleActionRequest request,
                                   Map<UUID, Device> devices, Map<UUID, DeviceGroup> groups, Home home) {
        if (request == null || request.getAction() == null) {
            throw new AppException(ErrorCode.AUTOMATION_ACTION_INVALID);
        }
        String action;
        try {
            action = request.getAction().trim().toUpperCase(Locale.ROOT);
        } catch (RuntimeException exception) {
            throw new AppException(ErrorCode.AUTOMATION_ACTION_INVALID);
        }
        if (RuleTiming.DELAY.equals(action)) {
            if (request.getDeviceId() != null || request.getSceneId() != null || request.getGroupId() != null
                    || RuleTiming.delaySeconds(request.getParameters()) < 0) {
                throw new AppException(ErrorCode.AUTOMATION_ACTION_INVALID);
            }
            return RuleAction.builder().rule(rule).action(action)
                    .parameters(new HashMap<>(Map.of(RuleTiming.SECONDS, RuleTiming.delaySeconds(request.getParameters()))))
                    .order(request.getOrder()).build();
        }
        if (request.getGroupId() != null) {
            if (request.getDeviceId() != null || request.getSceneId() != null) {
                throw new AppException(ErrorCode.AUTOMATION_ACTION_INVALID);
            }
            DeviceGroup group = groups.get(request.getGroupId());
            Map<String, Object> commandParameters = RuleTiming.commandParameters(request.getParameters());
            // At least one member must be able to do it; the others are skipped (and shown) when the rule runs.
            if (!DeviceActionValues.isValidParameters(action, commandParameters)
                    || group.getDevices().stream().noneMatch(member -> supportsWithUndo(member, action, request.getParameters()))) {
                throw new AppException(ErrorCode.AUTOMATION_ACTION_INVALID);
            }
            return RuleAction.builder().rule(rule).group(group).action(action)
                    .parameters(request.getParameters() == null ? new HashMap<>() : new HashMap<>(request.getParameters()))
                    .order(request.getOrder()).build();
        }
        if ("EXECUTE_SCENE".equals(action)) {
            if (request.getSceneId() == null || request.getDeviceId() != null
                    || (request.getParameters() != null && !request.getParameters().isEmpty())) {
                throw new AppException(ErrorCode.AUTOMATION_ACTION_INVALID);
            }
            Scene scene = sceneRepository.findByIdAndHomeId(request.getSceneId(), home.getId())
                    .orElseThrow(() -> new AppException(ErrorCode.SCENE_NOT_FOUND));
            if (!scene.isEnabled() || scene.getActions().isEmpty()) {
                throw new AppException(ErrorCode.AUTOMATION_ACTION_INVALID);
            }
            return RuleAction.builder().rule(rule).scene(scene).action(action).order(request.getOrder()).build();
        }
        if (request.getDeviceId() == null || request.getSceneId() != null) {
            throw new AppException(ErrorCode.AUTOMATION_ACTION_INVALID);
        }
        Device device = devices.get(request.getDeviceId());
        validateHome(device, home);
        if (!DeviceActionValues.isValidParameters(action, RuleTiming.commandParameters(request.getParameters()))
                || !supportsWithUndo(device, action, request.getParameters())) {
            throw new AppException(ErrorCode.AUTOMATION_ACTION_INVALID);
        }
        return RuleAction.builder().rule(rule).device(device).action(action)
                .parameters(request.getParameters() == null ? new HashMap<>() : new HashMap<>(request.getParameters()))
                .order(request.getOrder()).build();
    }

    /** The device can run the action and, when auto-off is set, also the command that undoes it. */
    private static boolean supportsWithUndo(Device device, String action, Map<String, Object> parameters) {
        int autoOff = RuleTiming.autoOffSeconds(parameters);
        if (autoOff < 0 || !device.supportsAction(action)) return false;
        if (autoOff == 0) return true;
        String undo = RuleTiming.undoAction(action, parameters);
        return undo != null && device.supportsAction(undo);
    }

    private int holdSeconds(Integer requested, TriggerType triggerType) {
        int seconds = requested == null ? 0 : requested;
        // A SCHEDULE rule has no conditions to hold.
        if (seconds < 0 || seconds > RuleTiming.MAX_HOLD_SECONDS || (seconds > 0 && triggerType == TriggerType.SCHEDULE)) {
            throw new AppException(ErrorCode.AUTOMATION_CONDITION_INVALID);
        }
        return seconds;
    }

    private Map<UUID, DeviceGroup> loadGroups(List<RuleConditionRequest> conditions, List<RuleActionRequest> actions, Home home) {
        Set<UUID> ids = new HashSet<>();
        conditions.stream().map(RuleConditionRequest::getGroupId).filter(Objects::nonNull).forEach(ids::add);
        actions.stream().filter(Objects::nonNull).map(RuleActionRequest::getGroupId).filter(Objects::nonNull).forEach(ids::add);
        Map<UUID, DeviceGroup> result = new HashMap<>();
        for (UUID id : ids) {
            DeviceGroup group = groupRepository.findByIdAndHomeId(id, home.getId())
                    .orElseThrow(() -> new AppException(ErrorCode.AUTOMATION_DEVICE_HOME_MISMATCH));
            if (group.getDevices().isEmpty()) throw new AppException(ErrorCode.AUTOMATION_ACTION_INVALID);
            result.put(id, group);
        }
        return result;
    }

    private Map<UUID, Device> loadDevices(List<RuleConditionRequest> conditions, List<RuleActionRequest> actions) {
        Set<UUID> ids = new HashSet<>();
        conditions.stream().map(RuleConditionRequest::getDeviceId).filter(Objects::nonNull).forEach(ids::add);
        actions.stream().map(RuleActionRequest::getDeviceId).filter(Objects::nonNull).forEach(ids::add);
        Map<UUID, Device> result = new HashMap<>();
        deviceRepository.findAllById(ids).forEach(device -> result.put(device.getId(), device));
        if (result.size() != ids.size()) throw new AppException(ErrorCode.DEVICE_NOT_FOUND);
        return result;
    }

    private void validateHome(Device device, Home home) {
        if (device == null) return;
        if (device.getRoom() == null || device.getRoom().getHome() == null
                || !home.getId().equals(device.getRoom().getHome().getId())) {
            throw new AppException(ErrorCode.AUTOMATION_DEVICE_HOME_MISMATCH);
        }
    }

    private void validateOrders(List<Integer> orders, ErrorCode errorCode) {
        if (orders.isEmpty() || orders.stream().anyMatch(Objects::isNull)
                || new HashSet<>(orders).size() != orders.size()) throw new AppException(errorCode);
        for (int index = 0; index < orders.size(); index++) {
            if (!orders.contains(index)) throw new AppException(errorCode);
        }
    }

    private void validateName(String name, UUID homeId, UUID excludedId) {
        if (name == null || name.isBlank() || name.trim().length() > 150) {
            throw new AppException(ErrorCode.AUTOMATION_NAME_INVALID);
        }
        boolean exists = excludedId == null ? ruleRepository.existsByHomeIdAndName(homeId, name.trim())
                : ruleRepository.existsByHomeIdAndNameAndIdNot(homeId, name.trim(), excludedId);
        if (exists) throw new AppException(ErrorCode.AUTOMATION_NAME_ALREADY_EXISTS);
    }

    private TriggerType parseTrigger(String raw) {
        try {
            return TriggerType.valueOf(raw.trim().toUpperCase(Locale.ROOT));
        } catch (RuntimeException exception) {
            throw new AppException(ErrorCode.AUTOMATION_TRIGGER_INVALID);
        }
    }

    private AutomationRule find(UUID id, UUID homeId) {
        AutomationRule rule = ruleRepository.findByIdAndHomeId(id, homeId)
                .orElseThrow(() -> new AppException(ErrorCode.AUTOMATION_RULE_NOT_FOUND));
        fetchActions(List.of(rule));
        return rule;
    }

    private void fetchActions(List<AutomationRule> rules) {
        if (!rules.isEmpty()) {
            ruleRepository.fetchActionsByIdIn(rules.stream().map(AutomationRule::getId).toList());
        }
    }

    private String normalize(String value) {
        return value == null || value.isBlank() ? null : value.trim();
    }

    private AutomationRuleResponse toResponse(AutomationRule rule) {
        return toResponse(rule, rule.getTriggerType() == TriggerType.SCHEDULE
                ? scheduleRepository.findAllByRuleIdOrderByScheduledTimeAsc(rule.getId()) : List.of());
    }

    private AutomationRuleResponse toResponse(AutomationRule rule, List<AutomationSchedule> times) {
        return AutomationRuleResponse.builder().id(rule.getId()).homeId(rule.getHome().getId())
                .schedules(times.stream().map(t -> ScheduleResponse.builder().id(t.getId()).scheduledTime(t.getScheduledTime())
                        .repeatDays(java.util.Arrays.asList(t.getRepeatDays())).active(t.isActive()).build()).toList())
                .name(rule.getName()).description(rule.getDescription()).triggerType(rule.getTriggerType().name())
                .enabled(rule.isEnabled()).holdSeconds(rule.getHoldSeconds()).createdAt(rule.getCreatedAt()).updatedAt(rule.getUpdatedAt())
                .conditions(rule.getConditions().stream().sorted(Comparator.comparingInt(RuleCondition::getOrder))
                        .map(condition -> RuleConditionResponse.builder().id(condition.getId())
                                .deviceId(condition.getDevice() == null ? null : condition.getDevice().getId())
                                .deviceName(condition.getDevice() == null ? null : condition.getDevice().getName())
                                .groupId(condition.getGroup() == null ? null : condition.getGroup().getId())
                                .groupName(condition.getGroup() == null ? null : condition.getGroup().getName())
                                .attribute(condition.getAttribute()).operator(condition.getOperator().name())
                                .expectedValue(condition.getExpectedValue())
                                .logicalOperator(condition.getLogicalOperator().name()).order(condition.getOrder()).build()).toList())
                .actions(rule.getActions().stream().sorted(Comparator.comparingInt(RuleAction::getOrder))
                        .map(action -> RuleActionResponse.builder().id(action.getId())
                                .deviceId(action.getDevice() == null ? null : action.getDevice().getId())
                                .deviceName(action.getDevice() == null ? null : action.getDevice().getName())
                                .sceneId(action.getScene() == null ? null : action.getScene().getId())
                                .sceneName(action.getScene() == null ? null : action.getScene().getName())
                                .groupId(action.getGroup() == null ? null : action.getGroup().getId())
                                .groupName(action.getGroup() == null ? null : action.getGroup().getName())
                                .action(action.getAction())
                                .parameters(action.getParameters()).order(action.getOrder()).build()).toList())
                .build();
    }

    public static AutomationExecutionResponse toExecutionResponse(AutomationExecution execution) {
        return AutomationExecutionResponse.builder().id(execution.getId()).ruleId(execution.getRule().getId())
                .ruleName(execution.getRule().getName()).triggerSource(execution.getTriggerSource())
                .status(execution.getStatus().name()).test(execution.isTest()).matchedAt(execution.getMatchedAt())
                .startedAt(execution.getStartedAt()).completedAt(execution.getCompletedAt())
                .resultDetail(execution.getResultDetail()).build();
    }

}
