package com.hesta.backend.service.automation;

import com.fasterxml.jackson.databind.node.BooleanNode;
import com.fasterxml.jackson.databind.node.IntNode;
import com.hesta.backend.entity.Device;
import com.hesta.backend.entity.RuleAction;
import com.hesta.backend.entity.RuleCondition;
import com.hesta.backend.enums.ConditionOperator;
import com.hesta.backend.exception.AppException;
import com.hesta.backend.exception.ErrorCode;
import org.junit.jupiter.api.Test;

import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertDoesNotThrow;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

class RuleStepValidatorTest {
    private final Device sensor = device();
    private final Device fan = device();
    private final Device light = device();

    private static Device device() {
        Device device = new Device();
        device.setId(UUID.randomUUID());
        return device;
    }

    private static RuleCondition condition(Device device, String attribute, ConditionOperator op, com.fasterxml.jackson.databind.JsonNode value) {
        return RuleCondition.builder().device(device).attribute(attribute).operator(op).expectedValue(value).build();
    }

    private static RuleAction action(Device device, String action, Map<String, Object> parameters) {
        return RuleAction.builder().device(device).action(action).parameters(new HashMap<>(parameters)).build();
    }

    private static RuleAction action(Device device, String action) {
        return action(device, action, Map.of());
    }

    private static RuleAction delay() {
        return RuleAction.builder().action(RuleTiming.DELAY).parameters(new HashMap<>(Map.of("seconds", 5))).build();
    }

    private static ErrorCode codeOf(Runnable call) {
        return assertThrows(AppException.class, call::run).getErrorCode();
    }

    @Test
    void acceptsDistinctStepsAndSequencesSeparatedByAWait() {
        RuleCondition hot = condition(sensor, "temperature", ConditionOperator.GT, IntNode.valueOf(30));
        assertDoesNotThrow(() -> RuleStepValidator.validate(List.of(hot), List.of(
                action(fan, "TURN_ON"), action(fan, "SET_SPEED", Map.of("speed", 2)), action(light, "TURN_ON"),
                delay(), action(fan, "TURN_OFF"))));
    }

    @Test
    void rejectsRepeatedCondition() {
        RuleCondition hot = condition(sensor, "temperature", ConditionOperator.GT, IntNode.valueOf(30));
        RuleCondition same = condition(sensor, "temperature", ConditionOperator.GT, IntNode.valueOf(30));
        assertEquals(ErrorCode.AUTOMATION_CONDITION_DUPLICATE,
                codeOf(() -> RuleStepValidator.validate(List.of(hot, same), List.of(action(fan, "TURN_ON")))));
    }

    @Test
    void rejectsRepeatedOrClashingCommandsBeforeAWait() {
        assertEquals(ErrorCode.AUTOMATION_ACTION_CONFLICT,
                codeOf(() -> RuleStepValidator.validate(List.of(), List.of(action(fan, "TURN_ON"), action(fan, "TURN_ON")))));
        assertEquals(ErrorCode.AUTOMATION_ACTION_CONFLICT,
                codeOf(() -> RuleStepValidator.validate(List.of(), List.of(action(fan, "TURN_ON"), action(fan, "TURN_OFF")))));
        assertEquals(ErrorCode.AUTOMATION_ACTION_CONFLICT,
                codeOf(() -> RuleStepValidator.validate(List.of(), List.of(
                        action(light, "SET_BRIGHTNESS", Map.of("level", 50)), action(light, "SET_BRIGHTNESS", Map.of("level", 80))))));
    }

    @Test
    void rejectsPowerCommandOnTheDeviceAConditionWatches() {
        RuleCondition fanOn = condition(fan, "power", ConditionOperator.EQ, BooleanNode.TRUE);
        assertEquals(ErrorCode.AUTOMATION_ACTION_SELF_TRIGGER,
                codeOf(() -> RuleStepValidator.validate(List.of(fanOn), List.of(action(fan, "TURN_OFF")))));
        assertDoesNotThrow(() -> RuleStepValidator.validate(List.of(fanOn), List.of(action(fan, "SET_SPEED", Map.of("speed", 3)))));
    }
}
