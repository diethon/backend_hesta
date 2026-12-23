package com.hesta.backend.service;

import com.hesta.backend.dto.request.GestureSettingsUpdateRequest;
import com.hesta.backend.dto.request.GestureShortcutItemRequest;
import com.hesta.backend.dto.request.GestureShortcutsUpdateRequest;
import com.hesta.backend.dto.response.GestureSettingsResponse;
import com.hesta.backend.dto.response.GestureShortcutItemResponse;
import com.hesta.backend.dto.response.GestureTargetsResponse;
import com.hesta.backend.dto.response.HomeGestureShortcutsResponse;
import com.hesta.backend.entity.Device;
import com.hesta.backend.entity.DeviceGroup;
import com.hesta.backend.entity.GestureBindingDocument;
import com.hesta.backend.entity.HomeGestureBinding;
import com.hesta.backend.entity.Room;
import com.hesta.backend.entity.Scene;
import com.hesta.backend.enums.AccessLevel;
import com.hesta.backend.enums.AccessScope;
import com.hesta.backend.enums.HomeRole;
import com.hesta.backend.enums.MemberStatus;
import com.hesta.backend.exception.AppException;
import com.hesta.backend.exception.ErrorCode;
import com.hesta.backend.repository.DeviceGroupRepository;
import com.hesta.backend.repository.DeviceRepository;
import com.hesta.backend.repository.HomeGestureBindingRepository;
import com.hesta.backend.repository.SceneRepository;
import com.hesta.backend.service.impl.GestureShortcutServiceImpl;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.mockito.ArgumentCaptor;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.mockito.junit.jupiter.MockitoSettings;
import org.mockito.quality.Strictness;

import java.time.OffsetDateTime;
import java.util.Collections;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

@ExtendWith(MockitoExtension.class)
@MockitoSettings(strictness = Strictness.LENIENT)
class GestureShortcutServiceTest {
    @Mock HomeAuthorizationService authorization;
    @Mock HomeGestureBindingRepository repository;
    @Mock DeviceRepository devices;
    @Mock SceneRepository scenes;
    @Mock DeviceGroupRepository groups;
    private GestureShortcutService service;
    private final UUID userId = UUID.randomUUID();
    private final UUID homeId = UUID.randomUUID();
    private final UUID lightA = UUID.randomUUID();
    private final UUID lightB = UUID.randomUUID();
    private final UUID fan1 = UUID.randomUUID();
    private final UUID fan2 = UUID.randomUUID();
    private final UUID curtain = UUID.randomUUID();
    private final UUID door = UUID.randomUUID();
    private final UUID tv = UUID.randomUUID();
    private final UUID pump = UUID.randomUUID();
    private final UUID sensor = UUID.randomUUID();
    private final UUID sceneId = UUID.randomUUID();
    private final UUID groupId = UUID.randomUUID();

    @BeforeEach
    void setUp() {
        service = new GestureShortcutServiceImpl(authorization, repository, devices, scenes, groups);
        OffsetDateTime t0 = OffsetDateTime.parse("2026-01-01T00:00:00Z");
        Room room = Room.builder().id(UUID.randomUUID()).name("Phòng khách").build();
        when(devices.findByHomeIdWithRoomAndNode(homeId)).thenReturn(List.of(
                device(fan2, "Quạt phòng ngủ", "FAN", t0.plusDays(3), room),
                device(lightB, "Đèn ngủ", "LIGHT", t0.plusDays(2), room),
                device(sensor, "Cảm biến", "TEMPERATURE_SENSOR", t0, room),
                device(curtain, "Rèm phòng khách", "GATE", t0, room),
                device(pump, "Máy bơm", "WATER_PUMP", t0, room),
                device(door, "Cửa cuốn gara", "ROLLING_DOOR", t0, room),
                device(tv, "TV phòng khách", "TV", t0, room),
                device(fan1, "Quạt phòng khách", "FAN", t0.plusDays(1), room),
                device(lightA, "Đèn trần", "LED", t0, room)));
        when(scenes.findAllByHomeIdOrderByNameAsc(homeId))
                .thenReturn(List.of(Scene.builder().id(sceneId).name("Xem phim").build()));
        when(groups.findByHomeIdOrderByName(homeId))
                .thenReturn(List.of(DeviceGroup.builder().id(groupId).name("Đèn tầng 1").build()));
        when(repository.saveAndFlush(any())).thenAnswer(inv -> inv.getArgument(0));
    }

    @Test
    void catalog_defaultsMatchFingerOrderAndAreValid() {
        GestureCatalog.DEFAULT_BINDINGS.forEach((context, table) -> table.forEach((key, binding) -> {
            String[] parts = GestureCatalog.splitKey(key);
            GestureCatalog.Gesture gesture = GestureCatalog.GESTURE_BY_CODE.get(parts[1]);
            assertThat(gesture).isNotNull();
            assertThat(gesture.reserved()).isFalse();
            assertThat(gesture.hands()).contains(parts[0]);
            assertThat(GestureCatalog.ACTION_BY_CODE.get(binding.action()).contexts()).contains(context);
        }));

        var catalog = service.getCatalog();
        assertThat(catalog.deviceTypes()).extracting(t -> t.code() + "=" + t.selectGesture()).containsExactly(
                "LIGHT=POINTING", "AC=TWO_FINGERS", "FAN=THREE_FINGERS", "CURTAIN=FOUR_FINGERS", "TV=OPEN_PALM",
                "ROLLING_DOOR=null", "WATER_PUMP=null");
        assertThat(catalog.defaults()).anySatisfy(d -> {
            assertThat(d.context()).isEqualTo("LIGHT");
            assertThat(d.gesture()).isEqualTo("FINGER_GUN");
            assertThat(d.action()).isEqualTo("DEVICE_NEXT");
        });
        assertThat(catalog.defaultGestureKeys()).containsExactlyInAnyOrder(
                "LEFT:POINTING", "LEFT:TWO_FINGERS", "LEFT:THREE_FINGERS", "LEFT:FOUR_FINGERS", "LEFT:OPEN_PALM",
                "RIGHT:OPEN_PALM", "RIGHT:FOUR_FINGERS", "RIGHT:FIST", "RIGHT:THUMBS_UP", "RIGHT:PINCH",
                "RIGHT:TWO_FINGERS", "RIGHT:POINTING", "RIGHT:FINGER_GUN", "RIGHT:SWIPE_RIGHT", "RIGHT:SWIPE_LEFT",
                "RIGHT:CIRCLE_CW", "RIGHT:CIRCLE_CCW", "RIGHT:SHAKA", "RIGHT:THREE_FINGERS",
                "RIGHT:MOVE_UP", "RIGHT:MOVE_DOWN", "LEFT:SHAKA");
        assertThat(catalog.shortcutActions()).extracting(a -> a.code() + "=" + a.targetKind())
                .containsExactly("SELECT_DEVICE=DEVICE", "RUN_SCENE=SCENE", "GROUP_ON=GROUP", "GROUP_OFF=GROUP");
        assertThat(catalog.gestures()).filteredOn(g -> g.code().equals("HAND_HEART"))
                .singleElement().satisfies(g -> assertThat(g.hands()).containsExactly("BOTH"));
        assertThat(catalog.gestures()).filteredOn(g -> g.code().equals("WAVE"))
                .singleElement().satisfies(g -> assertThat(g.hands()).containsExactly("RIGHT"));
    }

    @Test
    void targets_orderedByFingerOrderAndCreation_withDefaults() {
        when(authorization.loadAccessContext(homeId, userId)).thenReturn(context(HomeRole.OWNER));

        GestureTargetsResponse targets = service.getTargets(userId, homeId);

        assertThat(targets.devices()).extracting(GestureTargetsResponse.DeviceTarget::id)
                .containsExactly(lightA, lightB, fan1, fan2, curtain, tv, door, pump);
        assertThat(targets.devices()).filteredOn(GestureTargetsResponse.DeviceTarget::defaultDevice)
                .extracting(GestureTargetsResponse.DeviceTarget::id)
                .containsExactlyInAnyOrder(lightA, lightB, fan1, curtain, tv);
        assertThat(targets.devices()).filteredOn(d -> d.id().equals(door)).singleElement()
                .satisfies(d -> assertThat(d.gestureType()).isEqualTo("ROLLING_DOOR"));
        assertThat(targets.devices()).filteredOn(d -> d.id().equals(curtain)).singleElement()
                .satisfies(d -> assertThat(d.gestureType()).isEqualTo("CURTAIN"));
        assertThat(targets.scenes()).extracting(GestureTargetsResponse.NamedTarget::name).containsExactly("Xem phim");
    }

    @Test
    void targets_memberSeesOnlyVisibleDevicesAndAllowedScenes() {
        when(authorization.loadAccessContext(homeId, userId)).thenReturn(context(HomeRole.MEMBER));
        when(authorization.getVisibleDeviceIds(homeId, userId, AccessLevel.VIEW)).thenReturn(Set.of(fan2));
        when(authorization.canRunScene(userId, sceneId)).thenReturn(false);
        when(authorization.canControlGroup(userId, groupId)).thenReturn(true);

        GestureTargetsResponse targets = service.getTargets(userId, homeId);

        assertThat(targets.devices()).singleElement().satisfies(d -> {
            assertThat(d.id()).isEqualTo(fan2);
            assertThat(d.defaultDevice()).isFalse();  // computed over the whole home
        });
        assertThat(targets.scenes()).isEmpty();
        assertThat(targets.groups()).hasSize(1);
    }

    @Test
    void update_owner_savesAllShortcutKindsWithNames() {
        when(repository.findByHomeIdAndContext(homeId, "SHORTCUTS")).thenReturn(Optional.empty());

        HomeGestureShortcutsResponse response = service.updateShortcuts(userId, homeId, request(
                item("rock", null, "SELECT_DEVICE", fan2),
                item("ILOVEYOU", "LEFT", "SELECT_DEVICE", pump),
                item("FIST", "LEFT", "RUN_SCENE", sceneId),
                item("HAND_HEART", "BOTH", "GROUP_ON", groupId),
                item("THUMBS_UP+PINKY_UP", "COMBO", "GROUP_OFF", groupId),
                item("WAVE", "RIGHT", "NONE", null)));

        verify(authorization).requireOwner(userId, homeId);
        ArgumentCaptor<HomeGestureBinding> saved = ArgumentCaptor.forClass(HomeGestureBinding.class);
        verify(repository).saveAndFlush(saved.capture());
        assertThat(saved.getValue().getContext()).isEqualTo("SHORTCUTS");
        assertThat(saved.getValue().getUpdatedBy()).isEqualTo(userId);
        assertThat(saved.getValue().getBindings().getEntries()).containsExactlyInAnyOrderEntriesOf(Map.of(
                "RIGHT:ROCK", new GestureBindingDocument.Value("SELECT_DEVICE", fan2.toString()),
                "LEFT:ILOVEYOU", new GestureBindingDocument.Value("SELECT_DEVICE", pump.toString()),
                "LEFT:FIST", new GestureBindingDocument.Value("RUN_SCENE", sceneId.toString()),
                "BOTH:HAND_HEART", new GestureBindingDocument.Value("GROUP_ON", groupId.toString()),
                "COMBO:THUMBS_UP+PINKY_UP", new GestureBindingDocument.Value("GROUP_OFF", groupId.toString())));
        assertThat(response.canEdit()).isTrue();
        assertThat(response.shortcuts()).extracting(GestureShortcutItemResponse::targetName)
                .containsExactly("Quạt phòng ngủ", "Máy bơm", "Xem phim", "Đèn tầng 1", "Đèn tầng 1");
        assertThat(response.shortcuts().get(4).hand()).isEqualTo("COMBO");
        assertThat(response.shortcuts().get(4).gesture()).isEqualTo("THUMBS_UP+PINKY_UP");
    }

    @ParameterizedTest
    @CsvSource(delimiter = '|', value = {
            "POINTING|LEFT|điều khiển mặc định",
            "OPEN_PALM|LEFT|điều khiển mặc định",
            "SHAKA|LEFT|điều khiển mặc định",
            "FIST|RIGHT|điều khiển mặc định",
            "SWIPE_LEFT|RIGHT|điều khiển mặc định",
            "MOVE_UP|RIGHT|điều khiển mặc định",
            "VICTORY|RIGHT|điều khiển mặc định",
            "POINTING+ROCK|COMBO|điều khiển mặc định",
            "ROCK+FIST|COMBO|điều khiển mặc định",
            "OK_SIGN|RIGHT|cử chỉ hệ thống",
            "ARMS_CROSSED|BOTH|không tồn tại",
            "WAVE|LEFT|không thực hiện được",
            "HAND_HEART|RIGHT|không thực hiện được",
            "ROCK|BOTH|không thực hiện được",
            "ROCK|COMBO|TRÁI+PHẢI",
            "ROCK+WAVE|COMBO|tĩnh một tay",
            "ROCK|FOOT|Tay không hợp lệ",
            "MOONWALK|RIGHT|không tồn tại"
    })
    void update_invalidGesture_rejectedWithoutSaving(String gesture, String hand, String message) {
        assertInvalid(message, item(gesture, hand, "RUN_SCENE", sceneId));
    }

    @Test
    void update_invalidActionsAndTargets_rejected() {
        assertInvalid("không dùng được cho phím tắt", item("ROCK", "RIGHT", "POWER_ON", null));
        assertInvalid("cần chọn đối tượng", item("ROCK", "RIGHT", "RUN_SCENE", null));
        assertInvalid("không hợp lệ", new GestureShortcutItemRequest("ROCK", "RIGHT", "RUN_SCENE", "abc"));
        assertInvalid("Thiết bị", item("ROCK", "RIGHT", "SELECT_DEVICE", sensor));
        assertInvalid("Kịch bản", item("ROCK", "RIGHT", "RUN_SCENE", UUID.randomUUID()));
        assertInvalid("Nhóm thiết bị", item("ROCK", "RIGHT", "GROUP_ON", sceneId));
        // Lights and the first fan are reachable with the default gestures
        assertInvalid("Đèn ngủ đã có cử chỉ mặc định", item("ROCK", "RIGHT", "SELECT_DEVICE", lightB));
        assertInvalid("Quạt phòng khách đã có cử chỉ mặc định", item("ROCK", "RIGHT", "SELECT_DEVICE", fan1));
        assertInvalid("Rèm phòng khách đã có cử chỉ mặc định", item("ROCK", "RIGHT", "SELECT_DEVICE", curtain));
    }

    @Test
    void update_leftDefaultOverride_displacesPreviousDefaultAndAllowsReassigningIt() {
        when(authorization.loadAccessContext(homeId, userId)).thenReturn(context(HomeRole.OWNER));
        when(repository.findByHomeIdAndContext(homeId, "SHORTCUTS")).thenReturn(Optional.empty());

        // Assign left 3 fingers (default: FAN) to pump -> fan1 loses its default and can get LEFT:ROCK
        HomeGestureShortcutsResponse saved = service.updateShortcuts(userId, homeId, request(
                item("THREE_FINGERS", "LEFT", "SELECT_DEVICE", pump),
                item("ROCK", "LEFT", "SELECT_DEVICE", fan1)));

        assertThat(saved.shortcuts()).extracting(s -> s.hand() + ":" + s.gesture() + "->" + s.targetName())
                .containsExactly("LEFT:THREE_FINGERS->Máy bơm", "LEFT:ROCK->Quạt phòng khách");

        // getTargets reflects that FAN's default was overridden -> fan1 is no longer a defaultDevice
        HomeGestureBinding shortcutsRow = HomeGestureBinding.builder().homeId(homeId).context("SHORTCUTS")
                .bindings(new GestureBindingDocument(new java.util.LinkedHashMap<>(Map.of(
                        "LEFT:THREE_FINGERS", new GestureBindingDocument.Value("SELECT_DEVICE", pump.toString())))))
                .build();
        when(repository.findByHomeIdAndContext(homeId, "SHORTCUTS")).thenReturn(Optional.of(shortcutsRow));

        GestureTargetsResponse targets = service.getTargets(userId, homeId);
        assertThat(targets.devices()).filteredOn(GestureTargetsResponse.DeviceTarget::defaultDevice)
                .extracting(GestureTargetsResponse.DeviceTarget::id)
                .containsExactlyInAnyOrder(lightA, lightB, curtain, tv);

        // Overriding LEFT:POINTING (1 finger) displaces all lights so a light can get its own gesture
        HomeGestureShortcutsResponse lightOverride = service.updateShortcuts(userId, homeId, request(
                item("POINTING", "LEFT", "SELECT_DEVICE", pump),
                item("ROCK", "LEFT", "SELECT_DEVICE", lightA)));
        assertThat(lightOverride.shortcuts()).hasSize(2);
    }

    @Test
    void update_leftDefaultOverride_stillRejectsShakaRightHandAndCombos() {
        assertInvalid("điều khiển mặc định", item("SHAKA", "LEFT", "SELECT_DEVICE", pump));
        assertInvalid("điều khiển mặc định", item("POINTING", "RIGHT", "SELECT_DEVICE", pump));
        assertInvalid("điều khiển mặc định", item("FIST", "RIGHT", "SELECT_DEVICE", pump));
        assertInvalid("điều khiển mặc định", item("THREE_FINGERS+ROCK", "COMBO", "SELECT_DEVICE", pump));
        assertInvalid("điều khiển mặc định", item("THREE_FINGERS", "LEFT", "RUN_SCENE", sceneId));
        assertInvalid("điều khiển mặc định", item("THREE_FINGERS", "LEFT", "GROUP_ON", groupId));
    }

    @Test
    void updateSettings_keepsOtherFanShortcutWhenFanDefaultIsOverridden() {
        HomeGestureBinding shortcutsRow = HomeGestureBinding.builder().homeId(homeId).context("SHORTCUTS")
                .bindings(new GestureBindingDocument(new java.util.LinkedHashMap<>(Map.of(
                        "LEFT:THREE_FINGERS", new GestureBindingDocument.Value("SELECT_DEVICE", pump.toString()),
                        "RIGHT:ROCK", new GestureBindingDocument.Value("SELECT_DEVICE", fan2.toString())))))
                .build();
        when(repository.findByHomeIdAndContext(homeId, "SHORTCUTS")).thenReturn(Optional.of(shortcutsRow));

        service.updateSettings(userId, homeId, new GestureSettingsUpdateRequest(null, List.of(fan1), null, null));

        // Only SETTINGS was saved; SHORTCUTS did not drop fan2 because FAN's default 3-finger key is owned by pump
        verify(repository, org.mockito.Mockito.times(1)).saveAndFlush(any());
    }

    @Test
    void update_conflicts_rejected() {
        assertInvalid("đã được gán", item("ROCK", "RIGHT", "RUN_SCENE", sceneId), item("ROCK", "RIGHT", "GROUP_ON", groupId));
        assertInvalid("Xem phim đã có cử chỉ", item("ROCK", "RIGHT", "RUN_SCENE", sceneId), item("FIST", "LEFT", "RUN_SCENE", sceneId));
        assertInvalid("không dùng trong cử chỉ kết hợp",
                item("FIST+ROCK", "COMBO", "RUN_SCENE", sceneId), item("FIST", "LEFT", "GROUP_ON", groupId));
    }

    @Test
    void settings_withoutRow_returnDefaults() {
        when(authorization.loadAccessContext(homeId, userId)).thenReturn(context(HomeRole.MEMBER));
        GestureSettingsResponse settings = service.getSettings(userId, homeId);
        assertThat(settings.idleTimeoutSeconds()).isEqualTo(GestureShortcutServiceImpl.DEFAULT_IDLE_TIMEOUT_SECONDS);
        assertThat(settings.disabledDeviceIds()).isEmpty();
        assertThat(settings.speakerAnnouncements()).isTrue();
        assertThat(settings.requireActivation()).isTrue();
        assertThat(settings.canEdit()).isFalse();
    }

    @Test
    void updateSettings_speakerOnly_keepsTimeoutAndDisabledDevices() {
        when(repository.findByHomeIdAndContext(homeId, "SETTINGS")).thenReturn(Optional.of(settingsRow(Map.of(
                "IDLE_TIMEOUT_SECONDS", new GestureBindingDocument.Value("SET", "30"),
                "DISABLED_DEVICE:" + lightA, new GestureBindingDocument.Value("DISABLED", lightA.toString())))));

        GestureSettingsResponse saved = service.updateSettings(userId, homeId,
                new GestureSettingsUpdateRequest(null, null, false, null));

        assertThat(saved.speakerAnnouncements()).isFalse();
        assertThat(saved.idleTimeoutSeconds()).isEqualTo(30);
        assertThat(saved.disabledDeviceIds()).containsExactly(lightA);
        ArgumentCaptor<HomeGestureBinding> row = ArgumentCaptor.forClass(HomeGestureBinding.class);
        verify(repository).saveAndFlush(row.capture());
        assertThat(row.getValue().getBindings().getEntries().get("SPEAKER_ANNOUNCEMENTS").target()).isEqualTo("false");

        // a later timeout-only change keeps the speaker off
        when(repository.findByHomeIdAndContext(homeId, "SETTINGS")).thenReturn(Optional.of(row.getValue()));
        assertThat(service.updateSettings(userId, homeId, new GestureSettingsUpdateRequest(15, null, null, null))
                .speakerAnnouncements()).isFalse();
    }

    @Test
    void updateSettings_requireActivationOff_isSaved_andKeptByLaterChanges() {
        when(repository.findByHomeIdAndContext(homeId, "SETTINGS")).thenReturn(Optional.of(settingsRow(Map.of(
                "IDLE_TIMEOUT_SECONDS", new GestureBindingDocument.Value("SET", "30")))));

        GestureSettingsResponse saved = service.updateSettings(userId, homeId,
                new GestureSettingsUpdateRequest(null, null, null, false));

        assertThat(saved.requireActivation()).isFalse();
        assertThat(saved.idleTimeoutSeconds()).isEqualTo(30);
        assertThat(saved.speakerAnnouncements()).isTrue();
        ArgumentCaptor<HomeGestureBinding> row = ArgumentCaptor.forClass(HomeGestureBinding.class);
        verify(repository).saveAndFlush(row.capture());
        assertThat(row.getValue().getBindings().getEntries().get("REQUIRE_ACTIVATION").target()).isEqualTo("false");

        // a later speaker-only change keeps the start gesture off
        when(repository.findByHomeIdAndContext(homeId, "SETTINGS")).thenReturn(Optional.of(row.getValue()));
        assertThat(service.updateSettings(userId, homeId, new GestureSettingsUpdateRequest(null, null, false, null))
                .requireActivation()).isFalse();
    }

    @Test
    void settings_disabledDevices_areNotDefault_andNextDeviceBecomesDefault() {
        when(authorization.loadAccessContext(homeId, userId)).thenReturn(context(HomeRole.OWNER));
        HomeGestureBinding settingsRow = settingsRow(Map.of(
                "IDLE_TIMEOUT_SECONDS", new GestureBindingDocument.Value("SET", "30"),
                "DISABLED_DEVICE:" + lightA, new GestureBindingDocument.Value("DISABLED", lightA.toString()),
                "DISABLED_DEVICE:" + fan1, new GestureBindingDocument.Value("DISABLED", fan1.toString())));
        when(repository.findByHomeIdAndContext(homeId, "SETTINGS")).thenReturn(Optional.of(settingsRow));

        GestureTargetsResponse targets = service.getTargets(userId, homeId);
        assertThat(targets.devices()).filteredOn(d -> !d.gestureEnabled())
                .extracting(GestureTargetsResponse.DeviceTarget::id).containsExactlyInAnyOrder(lightA, fan1);
        assertThat(targets.devices()).filteredOn(GestureTargetsResponse.DeviceTarget::defaultDevice)
                .extracting(GestureTargetsResponse.DeviceTarget::id)
                .containsExactlyInAnyOrder(lightB, fan2, curtain, tv);
        assertThat(service.getSettings(userId, homeId).idleTimeoutSeconds()).isEqualTo(30);

        // a disabled device cannot get a shortcut
        assertInvalid("đang tắt điều khiển bằng cử chỉ", item("ROCK", "RIGHT", "SELECT_DEVICE", lightA));
    }

    @Test
    void updateSettings_savesRow_andDropsShortcutsOfUnreachableDevices() {
        HomeGestureBinding shortcutsRow = HomeGestureBinding.builder().homeId(homeId).context("SHORTCUTS")
                .bindings(new GestureBindingDocument(new java.util.LinkedHashMap<>(Map.of(
                        "RIGHT:ROCK", new GestureBindingDocument.Value("SELECT_DEVICE", fan2.toString()),
                        "BOTH:HAND_HEART", new GestureBindingDocument.Value("RUN_SCENE", sceneId.toString())))))
                .build();
        when(repository.findByHomeIdAndContext(homeId, "SHORTCUTS")).thenReturn(Optional.of(shortcutsRow));

        GestureSettingsResponse saved = service.updateSettings(userId, homeId,
                new GestureSettingsUpdateRequest(15, List.of(fan1, lightA), null, null));

        verify(authorization).requireOwner(userId, homeId);
        assertThat(saved.idleTimeoutSeconds()).isEqualTo(15);
        assertThat(saved.disabledDeviceIds()).containsExactlyInAnyOrder(fan1, lightA);
        ArgumentCaptor<HomeGestureBinding> rows = ArgumentCaptor.forClass(HomeGestureBinding.class);
        verify(repository, org.mockito.Mockito.times(2)).saveAndFlush(rows.capture());
        assertThat(rows.getAllValues().get(0).getContext()).isEqualTo("SETTINGS");
        // fan2 is now the default fan (fan1 disabled): its shortcut is removed, the scene shortcut stays
        assertThat(rows.getAllValues().get(1).getBindings().getEntries()).containsOnlyKeys("BOTH:HAND_HEART");
    }

    @Test
    void updateSettings_keepsAtLeastOneDeviceOfEachType_andRejectsUnknownDevices() {
        assertThatThrownBy(() -> service.updateSettings(userId, homeId,
                new GestureSettingsUpdateRequest(null, List.of(lightA, lightB), null, null)))
                .isInstanceOf(AppException.class).hasMessageContaining("Phải giữ ít nhất một đèn");
        assertThatThrownBy(() -> service.updateSettings(userId, homeId,
                new GestureSettingsUpdateRequest(null, List.of(tv), null, null)))
                .isInstanceOf(AppException.class).hasMessageContaining("Phải giữ ít nhất một");
        assertThatThrownBy(() -> service.updateSettings(userId, homeId,
                new GestureSettingsUpdateRequest(null, List.of(sensor), null, null)))
                .isInstanceOf(AppException.class).hasMessageContaining("không tồn tại");
        verify(repository, never()).saveAndFlush(any());
    }

    @Test
    void updateSettings_onlyTimeout_keepsDisabledDevices() {
        when(repository.findByHomeIdAndContext(homeId, "SETTINGS")).thenReturn(Optional.of(settingsRow(Map.of(
                "DISABLED_DEVICE:" + lightA, new GestureBindingDocument.Value("DISABLED", lightA.toString())))));

        GestureSettingsResponse saved = service.updateSettings(userId, homeId, new GestureSettingsUpdateRequest(0, null, null, null));

        assertThat(saved.idleTimeoutSeconds()).isZero();
        assertThat(saved.disabledDeviceIds()).containsExactly(lightA);
        verify(repository, org.mockito.Mockito.times(1)).saveAndFlush(any());
    }

    private HomeGestureBinding settingsRow(Map<String, GestureBindingDocument.Value> entries) {
        return HomeGestureBinding.builder().homeId(homeId).context("SETTINGS")
                .bindings(new GestureBindingDocument(new java.util.LinkedHashMap<>(entries))).build();
    }

    @Test
    void update_member_rejectedBeforeValidation() {
        org.mockito.Mockito.doThrow(new AppException(ErrorCode.UNAUTHORIZED))
                .when(authorization).requireOwner(userId, homeId);
        assertThatThrownBy(() -> service.updateShortcuts(userId, homeId, request(item("ROCK", "RIGHT", "RUN_SCENE", sceneId))))
                .isInstanceOf(AppException.class);
        verify(repository, never()).saveAndFlush(any());
    }

    @Test
    void get_withoutRow_returnsEmpty_and_withRow_resolvesNames() {
        when(authorization.loadAccessContext(homeId, userId)).thenReturn(context(HomeRole.MEMBER));
        when(repository.findByHomeIdAndContext(homeId, "SHORTCUTS")).thenReturn(Optional.empty());
        HomeGestureShortcutsResponse empty = service.getShortcuts(userId, homeId);
        assertThat(empty.shortcuts()).isEmpty();
        assertThat(empty.canEdit()).isFalse();

        UUID deletedScene = UUID.randomUUID();
        HomeGestureBinding row = HomeGestureBinding.builder().homeId(homeId).context("SHORTCUTS")
                .bindings(new GestureBindingDocument(new java.util.LinkedHashMap<>(Map.of(
                        "BOTH:HANDS_APART", new GestureBindingDocument.Value("RUN_SCENE", deletedScene.toString())))))
                .build();
        when(repository.findByHomeIdAndContext(homeId, "SHORTCUTS")).thenReturn(Optional.of(row));
        HomeGestureShortcutsResponse withRow = service.getShortcuts(userId, homeId);
        assertThat(withRow.shortcuts()).singleElement().satisfies(s -> {
            assertThat(s.hand()).isEqualTo("BOTH");
            assertThat(s.gesture()).isEqualTo("HANDS_APART");
            assertThat(s.targetName()).isNull();  // the scene was deleted
        });
        verify(authorization, org.mockito.Mockito.times(2)).requireAccess(userId, homeId);
    }

    @Test
    void reset_deletesRow() {
        HomeGestureShortcutsResponse response = service.resetShortcuts(userId, homeId);
        verify(authorization).requireOwner(userId, homeId);
        verify(repository).deleteByHomeIdAndContext(homeId, "SHORTCUTS");
        assertThat(response.shortcuts()).isEmpty();
    }

    private void assertInvalid(String message, GestureShortcutItemRequest... items) {
        assertThatThrownBy(() -> service.updateShortcuts(userId, homeId, request(items)))
                .isInstanceOf(AppException.class)
                .satisfies(e -> assertThat(((AppException) e).getErrorCode()).isEqualTo(ErrorCode.GESTURE_SHORTCUT_INVALID))
                .hasMessageContaining(message);
        verify(repository, never()).saveAndFlush(any());
    }

    private static GestureShortcutsUpdateRequest request(GestureShortcutItemRequest... items) {
        return new GestureShortcutsUpdateRequest(List.of(items));
    }

    private static GestureShortcutItemRequest item(String gesture, String hand, String action, UUID target) {
        return new GestureShortcutItemRequest(gesture, hand, action, target != null ? target.toString() : null);
    }

    private static Device device(UUID id, String name, String type, OffsetDateTime createdAt, Room room) {
        return Device.builder().id(id).name(name).deviceType(type).createdAt(createdAt).room(room).build();
    }

    private MemberAccessContext context(HomeRole role) {
        return new MemberAccessContext(homeId, userId, UUID.randomUUID(), role, MemberStatus.ACTIVE,
                AccessScope.ALL, Collections.emptyMap(), Collections.emptyMap());
    }
}
