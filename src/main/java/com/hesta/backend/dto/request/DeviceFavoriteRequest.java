package com.hesta.backend.dto.request;

import jakarta.validation.constraints.NotNull;
import lombok.AllArgsConstructor;
import lombok.Data;
import lombok.NoArgsConstructor;

@Data
@NoArgsConstructor
@AllArgsConstructor
public class DeviceFavoriteRequest {

    @NotNull(message = "INVALID_REQUEST")
    private Boolean favorite;
}
