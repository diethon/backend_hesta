package com.hesta.backend.dto.response;

/** One gesture shortcut; targetName is resolved for display (null when the target no longer exists). */
public record GestureShortcutItemResponse(String gesture, String hand, String action, String target, String targetName) {
}
