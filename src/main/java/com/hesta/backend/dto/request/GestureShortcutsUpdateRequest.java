package com.hesta.backend.dto.request;

import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Size;

import java.util.List;

/** Full replacement of the home's gesture shortcuts. An empty list removes every shortcut. */
public record GestureShortcutsUpdateRequest(
        @NotNull(message = "INVALID_REQUEST")
        @Size(max = 100, message = "INVALID_REQUEST")
        List<GestureShortcutItemRequest> shortcuts) {
}
