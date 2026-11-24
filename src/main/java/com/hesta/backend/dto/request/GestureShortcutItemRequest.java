package com.hesta.backend.dto.request;

/**
 * One user gesture shortcut.
 *
 * @param gesture gesture code; for hand = COMBO "LEFT_GESTURE+RIGHT_GESTURE" (e.g. "FIST+PINKY_UP")
 * @param hand    RIGHT | LEFT (one-hand gesture), BOTH (two-hand gesture) or COMBO; empty = RIGHT
 * @param action  SELECT_DEVICE | RUN_SCENE | GROUP_ON | GROUP_OFF
 * @param target  device / scene / device group id (UUID)
 */
public record GestureShortcutItemRequest(String gesture, String hand, String action, String target) {
}
