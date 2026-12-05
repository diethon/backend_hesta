package com.hesta.backend.service.automation;

import com.hesta.backend.entity.RuleAction;
import com.hesta.backend.entity.RuleCondition;
import com.hesta.backend.exception.AppException;
import com.hesta.backend.exception.ErrorCode;

import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Set;

/**
 * Rejects a rule whose own steps repeat or fight each other (same checks as the web/app editors):
 * a repeated condition, two commands of the same kind on one target before any wait,
 * or a power command on the very device a power condition watches (the rule would undo or retrigger itself).
 */
public final class RuleStepValidator {
    private static final Map<String, String> COMMAND_GROUPS = Map.ofEntries(
            Map.entry("TURN_ON", "power"), Map.entry("TURN_OFF", "power"),
            Map.entry("TOGGLE", "power"), Map.entry("SET_POWER", "power"),
            Map.entry("OPEN", "aperture"), Map.entry("CLOSE", "aperture"),
            Map.entry("STOP", "aperture"), Map.entry("SET_ANGLE", "aperture"),
            Map.entry("ENABLE_AUTO_LIGHT", "autoLight"), Map.entry("DISABLE_AUTO_LIGHT", "autoLight"),
            Map.entry("SET_RGB", "color"), Map.entry("SET_COLOR", "color"),
            Map.entry("SET_SPEED", "speed"), Map.entry("SET_FAN", "speed"));
    private static final Set<String> POWER_ATTRIBUTES = Set.of("power", "state");

    private RuleStepValidator() {
    }

    /** Both lists in rule order. */
    public static void validate(List<RuleCondition> conditions, List<RuleAction> actions) {
        for (int i = 0; i < conditions.size(); i++) {
            for (int j = 0; j < i; j++) {
                if (conditionKey(conditions.get(i)).equals(conditionKey(conditions.get(j)))) {
                    throw new AppException(ErrorCode.AUTOMATION_CONDITION_DUPLICATE);
                }
            }
        }

        int segmentStart = 0;
        for (int i = 0; i < actions.size(); i++) {
            RuleAction action = actions.get(i);
            if (RuleTiming.DELAY.equals(action.getAction())) {
                segmentStart = i + 1;
                continue;
            }
            String group = groupOf(action.getAction());
            for (int j = segmentStart; j < i; j++) {
                RuleAction earlier = actions.get(j);
                if (target(earlier).equals(target(action)) && groupOf(earlier.getAction()).equals(group)) {
                    throw new AppException(ErrorCode.AUTOMATION_ACTION_CONFLICT);
                }
            }
            if ("power".equals(group) && conditions.stream().anyMatch(c ->
                    POWER_ATTRIBUTES.contains(String.valueOf(c.getAttribute()).toLowerCase()) && target(c).equals(target(action)))) {
                throw new AppException(ErrorCode.AUTOMATION_ACTION_SELF_TRIGGER);
            }
        }
    }

    private static String groupOf(String action) {
        return COMMAND_GROUPS.getOrDefault(action, action);
    }

    private static String conditionKey(RuleCondition c) {
        return target(c) + "|" + String.valueOf(c.getAttribute()).toLowerCase() + "|" + c.getOperator()
                + "|" + (c.getExpectedValue() == null ? "null" : c.getExpectedValue().asText());
    }

    private static String target(RuleCondition c) {
        if (c.getGroup() != null) return "group:" + c.getGroup().getId();
        return "device:" + (c.getDevice() == null ? "" : c.getDevice().getId());
    }

    private static String target(RuleAction a) {
        if (a.getGroup() != null) return "group:" + a.getGroup().getId();
        if (a.getScene() != null) return "scene:" + a.getScene().getId();
        return "device:" + (a.getDevice() == null ? "" : Objects.toString(a.getDevice().getId()));
    }
}
