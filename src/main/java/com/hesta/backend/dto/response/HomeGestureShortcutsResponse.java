package com.hesta.backend.dto.response;

import java.time.OffsetDateTime;
import java.util.List;
import java.util.UUID;

/** The home's gesture shortcuts. canEdit: only the home owner can change them. */
public record HomeGestureShortcutsResponse(
        UUID homeId,
        boolean canEdit,
        List<GestureShortcutItemResponse> shortcuts,
        OffsetDateTime updatedAt) {
}
