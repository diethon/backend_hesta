package com.hesta.backend.entity;

import com.fasterxml.jackson.annotation.JsonAnyGetter;
import com.fasterxml.jackson.annotation.JsonAnySetter;
import com.fasterxml.jackson.annotation.JsonIgnore;
import com.fasterxml.jackson.annotation.JsonInclude;

import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Objects;

/**
 * JSON content of {@code home_gesture_bindings.bindings}:
 * {@code {"RIGHT:FIST": {"action": "POWER_OFF"}, "LEFT:ROCK": {"action": "RUN_SCENE", "target": "<uuid>"}}}.
 * A concrete (non-generic) class so Hibernate's JSON mapping keeps the value type.
 */
public class GestureBindingDocument {

    @JsonInclude(JsonInclude.Include.NON_NULL)
    public record Value(String action, String target) {
    }

    private final Map<String, Value> entries = new LinkedHashMap<>();

    public GestureBindingDocument() {
    }

    public GestureBindingDocument(Map<String, Value> entries) {
        if (entries != null) {
            this.entries.putAll(entries);
        }
    }

    @JsonAnyGetter
    public Map<String, Value> getEntries() {
        return entries;
    }

    @JsonAnySetter
    public void put(String key, Value value) {
        entries.put(key, value);
    }

    @JsonIgnore
    public boolean isEmpty() {
        return entries.isEmpty();
    }

    @Override
    public boolean equals(Object o) {
        return this == o || (o instanceof GestureBindingDocument other && entries.equals(other.entries));
    }

    @Override
    public int hashCode() {
        return Objects.hash(entries);
    }
}
