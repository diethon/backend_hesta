package com.hesta.backend.controller;

import com.hesta.backend.config.SecurityConfig;
import com.hesta.backend.dto.response.GestureCatalogResponse;
import com.hesta.backend.dto.response.GestureSettingsResponse;
import com.hesta.backend.dto.response.GestureShortcutItemResponse;
import com.hesta.backend.dto.response.GestureTargetsResponse;
import com.hesta.backend.dto.response.HomeGestureShortcutsResponse;
import com.hesta.backend.enums.AccountStatus;
import com.hesta.backend.exception.AppException;
import com.hesta.backend.exception.ErrorCode;
import com.hesta.backend.security.CustomAccessDeniedHandler;
import com.hesta.backend.security.CustomAuthenticationEntryPoint;
import com.hesta.backend.security.CustomUserDetails;
import com.hesta.backend.security.CustomUserDetailsService;
import com.hesta.backend.security.JwtAuthenticationFilter;
import com.hesta.backend.security.JwtTokenProvider;
import com.hesta.backend.service.GestureShortcutService;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.autoconfigure.security.servlet.UserDetailsServiceAutoConfiguration;
import org.springframework.boot.test.autoconfigure.web.servlet.WebMvcTest;
import org.springframework.context.annotation.Import;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.authority.SimpleGrantedAuthority;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.test.web.servlet.MockMvc;

import java.util.List;
import java.util.UUID;

import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.argThat;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;
import static org.springframework.security.test.web.servlet.request.SecurityMockMvcRequestPostProcessors.authentication;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.delete;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.put;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

@WebMvcTest(controllers = GestureShortcutController.class,
        excludeAutoConfiguration = UserDetailsServiceAutoConfiguration.class)
@Import({SecurityConfig.class, JwtAuthenticationFilter.class, CustomAuthenticationEntryPoint.class,
        CustomAccessDeniedHandler.class})
class GestureShortcutControllerTest {
    @Autowired MockMvc mvc;
    @MockitoBean GestureShortcutService service;
    @MockitoBean JwtTokenProvider jwtTokenProvider;
    @MockitoBean CustomUserDetailsService userDetailsService;
    private final UUID userId = UUID.fromString("00000000-0000-4000-8000-000000000500");
    private final UUID homeId = UUID.fromString("00000000-0000-4000-8000-000000000001");
    private final UUID deviceId = UUID.fromString("00000000-0000-4000-8000-000000000777");

    @Test
    void getCatalog_authenticated_returnsCatalog() throws Exception {
        when(service.getCatalog()).thenReturn(new GestureCatalogResponse(
                List.of(new GestureCatalogResponse.GestureDefinition("ROCK", "Dấu Rock", "", "STATIC_ONE_HAND",
                        List.of("HAGRID"), false, null, List.of("RIGHT", "LEFT"))),
                List.of(new GestureCatalogResponse.DeviceTypeDefinition("TV", "TV", "OPEN_PALM")),
                List.of(), List.of("LEFT:OPEN_PALM"), List.of()));
        mvc.perform(get("/api/v1/gestures/catalog").with(authentication(principal())))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(1000))
                .andExpect(jsonPath("$.result.gestures[0].hands[1]").value("LEFT"))
                .andExpect(jsonPath("$.result.deviceTypes[0].selectGesture").value("OPEN_PALM"))
                .andExpect(jsonPath("$.result.defaultGestureKeys[0]").value("LEFT:OPEN_PALM"));
    }

    @Test
    void getShortcuts_passesPrincipalId() throws Exception {
        when(service.getShortcuts(userId, homeId)).thenReturn(new HomeGestureShortcutsResponse(homeId, false, List.of(
                new GestureShortcutItemResponse("FIST+ROCK", "COMBO", "RUN_SCENE", "s1", "Xem phim")), null));
        mvc.perform(get(base()).with(authentication(principal())))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.result.canEdit").value(false))
                .andExpect(jsonPath("$.result.shortcuts[0].hand").value("COMBO"))
                .andExpect(jsonPath("$.result.shortcuts[0].targetName").value("Xem phim"));
    }

    @Test
    void putShortcuts_passesTypedRequest() throws Exception {
        when(service.updateShortcuts(eq(userId), eq(homeId), any()))
                .thenReturn(new HomeGestureShortcutsResponse(homeId, true, List.of(), null));
        mvc.perform(put(base()).with(authentication(principal()))
                        .contentType("application/json")
                        .content("""
                                {"shortcuts":[{"gesture":"ROCK","hand":"LEFT","action":"SELECT_DEVICE","target":"%s"}]}
                                """.formatted(deviceId)))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.result.canEdit").value(true));
        verify(service).updateShortcuts(eq(userId), eq(homeId), argThat(r ->
                r.shortcuts().size() == 1
                        && r.shortcuts().get(0).hand().equals("LEFT")
                        && r.shortcuts().get(0).target().equals(deviceId.toString())));
    }

    @Test
    void putShortcuts_missingList_returns400WithoutCallingService() throws Exception {
        mvc.perform(put(base()).with(authentication(principal()))
                        .contentType("application/json").content("{}"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.code").value(ErrorCode.INVALID_REQUEST.getCode()));
        verifyNoInteractions(service);
    }

    @Test
    void putShortcuts_invalid_returnsServiceMessage() throws Exception {
        when(service.updateShortcuts(eq(userId), eq(homeId), any()))
                .thenThrow(new AppException(ErrorCode.GESTURE_SHORTCUT_INVALID,
                        "Cử chỉ Nắm tay (tay phải) đang dùng cho điều khiển mặc định"));
        mvc.perform(put(base()).with(authentication(principal()))
                        .contentType("application/json")
                        .content("""
                                {"shortcuts":[{"gesture":"FIST","action":"RUN_SCENE","target":"x"}]}
                                """))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.code").value(1800))
                .andExpect(jsonPath("$.message").value("Cử chỉ Nắm tay (tay phải) đang dùng cho điều khiển mặc định"));
    }

    @Test
    void deleteShortcuts_and_getTargets_routeToService() throws Exception {
        when(service.resetShortcuts(userId, homeId)).thenReturn(new HomeGestureShortcutsResponse(homeId, true, List.of(), null));
        when(service.getTargets(userId, homeId)).thenReturn(new GestureTargetsResponse(homeId, List.of(
                new GestureTargetsResponse.DeviceTarget(deviceId, "Quạt 2", "FAN", "FAN", null, null, null, false, true)),
                List.of(), List.of()));
        mvc.perform(delete(base()).with(authentication(principal())))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.result.shortcuts").isEmpty());
        mvc.perform(get("/api/v1/homes/" + homeId + "/gesture-targets").with(authentication(principal())))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.result.devices[0].defaultDevice").value(false));
        verify(service).resetShortcuts(userId, homeId);
    }

    @Test
    void gestureSettings_getAndPut_routeToService() throws Exception {
        when(service.getSettings(userId, homeId))
                .thenReturn(new GestureSettingsResponse(homeId, true, 60, List.of(deviceId), true, true, null));
        when(service.updateSettings(eq(userId), eq(homeId), argThat(r ->
                r.idleTimeoutSeconds() == 30 && r.disabledDeviceIds().equals(List.of(deviceId))
                        && Boolean.FALSE.equals(r.speakerAnnouncements())
                        && Boolean.FALSE.equals(r.requireActivation()))))
                .thenReturn(new GestureSettingsResponse(homeId, true, 30, List.of(deviceId), false, false, null));
        String url = "/api/v1/homes/" + homeId + "/gesture-settings";
        mvc.perform(get(url).with(authentication(principal())))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.result.idleTimeoutSeconds").value(60))
                .andExpect(jsonPath("$.result.speakerAnnouncements").value(true))
                .andExpect(jsonPath("$.result.requireActivation").value(true))
                .andExpect(jsonPath("$.result.disabledDeviceIds[0]").value(deviceId.toString()));
        mvc.perform(put(url).with(authentication(principal()))
                        .contentType("application/json")
                        .content("{\"idleTimeoutSeconds\":30,\"disabledDeviceIds\":[\"" + deviceId + "\"],"
                                + "\"speakerAnnouncements\":false,\"requireActivation\":false}"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.result.idleTimeoutSeconds").value(30))
                .andExpect(jsonPath("$.result.speakerAnnouncements").value(false))
                .andExpect(jsonPath("$.result.requireActivation").value(false));
    }

    @Test
    void anonymous_returns401() throws Exception {
        mvc.perform(get(base())).andExpect(status().isUnauthorized());
        mvc.perform(get("/api/v1/gestures/catalog")).andExpect(status().isUnauthorized());
    }

    private UsernamePasswordAuthenticationToken principal() {
        var details = new CustomUserDetails(userId, "gesture@example.com", "", AccountStatus.ACTIVE,
                List.of(new SimpleGrantedAuthority("ROLE_USER")));
        return new UsernamePasswordAuthenticationToken(details, null, details.getAuthorities());
    }

    private String base() {
        return "/api/v1/homes/" + homeId + "/gesture-shortcuts";
    }
}
