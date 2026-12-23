package com.hesta.backend.service.impl;

import com.hesta.backend.dto.request.GestureSettingsUpdateRequest;
import com.hesta.backend.dto.request.GestureShortcutItemRequest;
import com.hesta.backend.dto.request.GestureShortcutsUpdateRequest;
import com.hesta.backend.dto.response.GestureCatalogResponse;
import com.hesta.backend.dto.response.GestureSettingsResponse;
import com.hesta.backend.dto.response.GestureShortcutItemResponse;
import com.hesta.backend.dto.response.GestureTargetsResponse;
import com.hesta.backend.dto.response.HomeGestureShortcutsResponse;
import com.hesta.backend.entity.Device;
import com.hesta.backend.entity.DeviceGroup;
import com.hesta.backend.entity.GestureBindingDocument;
import com.hesta.backend.entity.HomeGestureBinding;
import com.hesta.backend.entity.Scene;
import com.hesta.backend.enums.AccessLevel;
import com.hesta.backend.exception.AppException;
import com.hesta.backend.exception.ErrorCode;
import com.hesta.backend.repository.DeviceGroupRepository;
import com.hesta.backend.repository.DeviceRepository;
import com.hesta.backend.repository.HomeGestureBindingRepository;
import com.hesta.backend.repository.SceneRepository;
import com.hesta.backend.service.GestureCatalog;
import com.hesta.backend.service.GestureShortcutService;
import com.hesta.backend.service.HomeAuthorizationService;
import lombok.RequiredArgsConstructor;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.function.Supplier;

@Service
@RequiredArgsConstructor
public class GestureShortcutServiceImpl implements GestureShortcutService {
    /** home_gesture_bindings.context of the row that holds the shortcuts. */
    static final String SHORTCUTS_CONTEXT = "SHORTCUTS";
    /**
     * home_gesture_bindings.context of the row that holds the gesture settings, kept in the same JSON shape
     * (no new table): {@code {"IDLE_TIMEOUT_SECONDS": {"action": "SET", "target": "60"},
     * "SPEAKER_ANNOUNCEMENTS": {"action": "SET", "target": "true"},
     * "REQUIRE_ACTIVATION": {"action": "SET", "target": "true"},
     * "DISABLED_DEVICE:<uuid>": {"action": "DISABLED", "target": "<uuid>"}}}.
     */
    static final String SETTINGS_CONTEXT = "SETTINGS";
    static final String IDLE_TIMEOUT_KEY = "IDLE_TIMEOUT_SECONDS";
    /** Gesture camera reads its results aloud on the home speaker (gestures only; the voice assistant is separate). */
    static final String SPEAKER_ANNOUNCEMENTS_KEY = "SPEAKER_ANNOUNCEMENTS";
    public static final boolean DEFAULT_SPEAKER_ANNOUNCEMENTS = true;
    /**
     * Gesture control must be started with the start gesture (SHAKA on both hands). Off = the camera controls the
     * devices as soon as it sees a gesture, and the idle timeout does not apply.
     */
    static final String REQUIRE_ACTIVATION_KEY = "REQUIRE_ACTIVATION";
    public static final boolean DEFAULT_REQUIRE_ACTIVATION = true;
    static final String DISABLED_DEVICE_PREFIX = "DISABLED_DEVICE:";
    /** Without a setting, gesture control turns itself off after 60 s without any recognized gesture. */
    public static final int DEFAULT_IDLE_TIMEOUT_SECONDS = 60;
    static final int MAX_IDLE_TIMEOUT_SECONDS = 3600;

    private final HomeAuthorizationService authorizationService;
    private final HomeGestureBindingRepository bindingRepository;
    private final DeviceRepository deviceRepository;
    private final SceneRepository sceneRepository;
    private final DeviceGroupRepository deviceGroupRepository;

    @Override
    public GestureCatalogResponse getCatalog() {
        var gestures = GestureCatalog.GESTURES.stream()
                .map(g -> new GestureCatalogResponse.GestureDefinition(g.code(), g.nameVi(), g.descriptionVi(),
                        g.category(), g.sources(), g.reserved(), g.reservedReason(), g.hands()))
                .toList();
        Map<String, String> selectGesture = new LinkedHashMap<>();
        GestureCatalog.DEFAULT_BINDINGS.get(GestureCatalog.GLOBAL).forEach((key, binding) -> {
            if ("SELECT_TYPE".equals(binding.action())) {
                selectGesture.put(binding.target(), GestureCatalog.splitKey(key)[1]);
            }
        });
        var deviceTypes = GestureCatalog.DEVICE_TYPES.stream()
                .map(t -> new GestureCatalogResponse.DeviceTypeDefinition(t.code(), t.nameVi(), selectGesture.get(t.code())))
                .toList();
        List<GestureCatalogResponse.DefaultGesture> defaults = new ArrayList<>();
        GestureCatalog.DEFAULT_BINDINGS.forEach((context, table) -> table.forEach((key, binding) -> {
            String[] parts = GestureCatalog.splitKey(key);
            defaults.add(new GestureCatalogResponse.DefaultGesture(context, parts[0], parts[1], binding.action(),
                    GestureCatalog.ACTION_BY_CODE.get(binding.action()).nameVi(), binding.target()));
        }));
        var actions = GestureCatalog.SHORTCUT_ACTIONS.stream()
                .map(GestureCatalog.ACTION_BY_CODE::get)
                .map(a -> new GestureCatalogResponse.ShortcutActionDefinition(a.code(), a.nameVi(), a.targetKind()))
                .toList();
        return new GestureCatalogResponse(gestures, deviceTypes, defaults,
                List.copyOf(GestureCatalog.DEFAULT_GESTURE_KEYS), actions);
    }

    @Override
    @Transactional(readOnly = true)
    public HomeGestureShortcutsResponse getShortcuts(UUID userId, UUID homeId) {
        authorizationService.requireAccess(userId, homeId);
        boolean canEdit = authorizationService.loadAccessContext(homeId, userId).isOwner();
        return bindingRepository.findByHomeIdAndContext(homeId, SHORTCUTS_CONTEXT)
                .map(row -> toResponse(homeId, canEdit, row.getBindings(), row.getUpdatedAt(), lazyIndex(homeId)))
                .orElseGet(() -> new HomeGestureShortcutsResponse(homeId, canEdit, List.of(), null));
    }

    @Override
    @Transactional
    public HomeGestureShortcutsResponse updateShortcuts(UUID userId, UUID homeId, GestureShortcutsUpdateRequest request) {
        authorizationService.requireOwner(userId, homeId);
        if (request == null || request.shortcuts() == null) {
            throw new AppException(ErrorCode.INVALID_REQUEST);
        }
        Supplier<TargetIndex> index = lazyIndex(homeId);
        GestureBindingDocument validated = validate(request.shortcuts(), index);

        HomeGestureBinding row = bindingRepository.findByHomeIdAndContext(homeId, SHORTCUTS_CONTEXT)
                .orElseGet(() -> HomeGestureBinding.builder().homeId(homeId).context(SHORTCUTS_CONTEXT).build());
        row.setBindings(validated);
        row.setUpdatedBy(userId);
        HomeGestureBinding saved = bindingRepository.saveAndFlush(row);
        return toResponse(homeId, true, saved.getBindings(), saved.getUpdatedAt(), index);
    }

    @Override
    @Transactional
    public HomeGestureShortcutsResponse resetShortcuts(UUID userId, UUID homeId) {
        authorizationService.requireOwner(userId, homeId);
        bindingRepository.deleteByHomeIdAndContext(homeId, SHORTCUTS_CONTEXT);
        return new HomeGestureShortcutsResponse(homeId, true, List.of(), null);
    }

    @Override
    @Transactional(readOnly = true)
    public GestureTargetsResponse getTargets(UUID userId, UUID homeId) {
        authorizationService.requireAccess(userId, homeId);
        boolean owner = authorizationService.loadAccessContext(homeId, userId).isOwner();
        Set<UUID> visible = owner ? null : authorizationService.getVisibleDeviceIds(homeId, userId, AccessLevel.VIEW);
        TargetIndex index = loadIndex(homeId);

        var devices = index.devices().values().stream()
                .filter(d -> visible == null || visible.contains(d.getId()))
                .map(d -> new GestureTargetsResponse.DeviceTarget(
                        d.getId(), d.getName(), d.getDeviceType(), GestureCatalog.gestureType(d.getDeviceType()),
                        d.getRoom() != null ? d.getRoom().getId() : null,
                        d.getRoom() != null ? d.getRoom().getName() : null,
                        d.getNode() != null ? d.getNode().getId() : null,
                        index.defaultDevices().contains(d.getId()),
                        !index.disabledDevices().contains(d.getId())))
                .toList();
        var scenes = index.scenes().entrySet().stream()
                .filter(e -> owner || authorizationService.canRunScene(userId, e.getKey()))
                .map(e -> new GestureTargetsResponse.NamedTarget(e.getKey(), e.getValue()))
                .toList();
        var groups = index.groups().entrySet().stream()
                .filter(e -> owner || authorizationService.canControlGroup(userId, e.getKey()))
                .map(e -> new GestureTargetsResponse.NamedTarget(e.getKey(), e.getValue()))
                .toList();
        return new GestureTargetsResponse(homeId, devices, scenes, groups);
    }

    @Override
    @Transactional(readOnly = true)
    public GestureSettingsResponse getSettings(UUID userId, UUID homeId) {
        authorizationService.requireAccess(userId, homeId);
        boolean canEdit = authorizationService.loadAccessContext(homeId, userId).isOwner();
        HomeGestureBinding row = bindingRepository.findByHomeIdAndContext(homeId, SETTINGS_CONTEXT).orElse(null);
        return toSettingsResponse(homeId, canEdit, row);
    }

    /**
     * Saves the idle timeout, the start-gesture requirement, the speaker announcements and / or the devices excluded from gesture control (null = keep). Every gesture type
     * keeps at least one enabled device, so a device can only be excluded when its type has 2 or more devices.
     * Shortcuts that select a device which is now disabled, or which became a default device (the first enabled
     * device of its type), are removed: such a device can no longer have a shortcut.
     */
    @Override
    @Transactional
    public GestureSettingsResponse updateSettings(UUID userId, UUID homeId, GestureSettingsUpdateRequest request) {
        authorizationService.requireOwner(userId, homeId);
        if (request == null) {
            throw new AppException(ErrorCode.INVALID_REQUEST);
        }
        HomeGestureBinding row = bindingRepository.findByHomeIdAndContext(homeId, SETTINGS_CONTEXT)
                .orElseGet(() -> HomeGestureBinding.builder().homeId(homeId).context(SETTINGS_CONTEXT).build());
        int idleTimeout = request.idleTimeoutSeconds() != null
                ? request.idleTimeoutSeconds() : idleTimeoutOf(row.getBindings());
        if (idleTimeout < 0 || idleTimeout > MAX_IDLE_TIMEOUT_SECONDS) {
            throw invalid("Thời gian tự tắt phải từ 0 đến " + MAX_IDLE_TIMEOUT_SECONDS + " giây");
        }
        boolean speakerAnnouncements = request.speakerAnnouncements() != null
                ? request.speakerAnnouncements() : speakerAnnouncementsOf(row.getBindings());
        boolean requireActivation = request.requireActivation() != null
                ? request.requireActivation() : requireActivationOf(row.getBindings());

        TargetIndex index = loadIndex(homeId);
        Set<UUID> disabled;
        if (request.disabledDeviceIds() != null) {
            disabled = new LinkedHashSet<>();
            Map<String, Integer> enabledLeft = new HashMap<>();
            index.devices().values().forEach(d ->
                    enabledLeft.merge(GestureCatalog.gestureType(d.getDeviceType()), 1, Integer::sum));
            for (UUID id : request.disabledDeviceIds()) {
                Device device = id != null ? index.devices().get(id) : null;
                if (device == null) {
                    throw invalid("Thiết bị (điều khiển được bằng cử chỉ) không tồn tại trong nhà này: " + id);
                }
                if (!disabled.add(id)) {
                    continue;
                }
                String type = GestureCatalog.gestureType(device.getDeviceType());
                if (enabledLeft.merge(type, -1, Integer::sum) < 1) {
                    throw invalid("Phải giữ ít nhất một " + typeName(type).toLowerCase(Locale.ROOT)
                            + " được điều khiển bằng cử chỉ");
                }
            }
        } else {
            disabled = index.disabledDevices();
        }

        Map<String, GestureBindingDocument.Value> entries = new LinkedHashMap<>();
        entries.put(IDLE_TIMEOUT_KEY, new GestureBindingDocument.Value("SET", Integer.toString(idleTimeout)));
        entries.put(SPEAKER_ANNOUNCEMENTS_KEY,
                new GestureBindingDocument.Value("SET", Boolean.toString(speakerAnnouncements)));
        entries.put(REQUIRE_ACTIVATION_KEY,
                new GestureBindingDocument.Value("SET", Boolean.toString(requireActivation)));
        disabled.forEach(id -> entries.put(DISABLED_DEVICE_PREFIX + id,
                new GestureBindingDocument.Value("DISABLED", id.toString())));
        row.setBindings(new GestureBindingDocument(entries));
        row.setUpdatedBy(userId);
        HomeGestureBinding saved = bindingRepository.saveAndFlush(row);

        if (request.disabledDeviceIds() != null) {
            removeUnreachableDeviceShortcuts(homeId, userId, index, disabled);
        }
        return toSettingsResponse(homeId, true, saved);
    }

    /** Drops SELECT_DEVICE shortcuts whose device is disabled or is now reachable with the default gestures. */
    private void removeUnreachableDeviceShortcuts(UUID homeId, UUID userId, TargetIndex baseIndex, Set<UUID> disabled) {
        bindingRepository.findByHomeIdAndContext(homeId, SHORTCUTS_CONTEXT).ifPresent(row -> {
            Map<String, GestureBindingDocument.Value> kept = new LinkedHashMap<>(row.getBindings().getEntries());
            boolean changed = kept.entrySet().removeIf(e -> {
                GestureBindingDocument.Value value = e.getValue();
                UUID target = "SELECT_DEVICE".equals(value.action()) ? parseUuid(value.target()) : null;
                return target != null && disabled.contains(target);
            });
            // Repeat to fixed point: dropping a shortcut that overrode a default left-hand key restores that type's default.
            boolean droppedInPass;
            do {
                Set<String> overridden = overriddenTypesOf(kept);
                Set<UUID> effectiveDefaults = indexWith(baseIndex, disabled, overridden).defaultDevices();
                droppedInPass = kept.entrySet().removeIf(e -> {
                    GestureBindingDocument.Value value = e.getValue();
                    UUID target = "SELECT_DEVICE".equals(value.action()) ? parseUuid(value.target()) : null;
                    return target != null && effectiveDefaults.contains(target);
                });
                changed |= droppedInPass;
            } while (droppedInPass);
            if (changed) {
                row.setBindings(new GestureBindingDocument(kept));
                row.setUpdatedBy(userId);
                bindingRepository.saveAndFlush(row);
            }
        });
    }

    private static GestureSettingsResponse toSettingsResponse(UUID homeId, boolean canEdit, HomeGestureBinding row) {
        GestureBindingDocument document = row != null ? row.getBindings() : null;
        return new GestureSettingsResponse(homeId, canEdit, idleTimeoutOf(document),
                List.copyOf(disabledDevicesOf(document)), speakerAnnouncementsOf(document),
                requireActivationOf(document), row != null ? row.getUpdatedAt() : null);
    }

    static boolean speakerAnnouncementsOf(GestureBindingDocument document) {
        return booleanOf(document, SPEAKER_ANNOUNCEMENTS_KEY, DEFAULT_SPEAKER_ANNOUNCEMENTS);
    }

    static boolean requireActivationOf(GestureBindingDocument document) {
        return booleanOf(document, REQUIRE_ACTIVATION_KEY, DEFAULT_REQUIRE_ACTIVATION);
    }

    private static boolean booleanOf(GestureBindingDocument document, String key, boolean fallback) {
        GestureBindingDocument.Value value = document != null ? document.getEntries().get(key) : null;
        if (value == null || value.target() == null) {
            return fallback;
        }
        String raw = value.target().trim();
        if ("true".equalsIgnoreCase(raw)) {
            return true;
        }
        return "false".equalsIgnoreCase(raw) ? false : fallback;
    }

    static int idleTimeoutOf(GestureBindingDocument document) {
        GestureBindingDocument.Value value = document != null ? document.getEntries().get(IDLE_TIMEOUT_KEY) : null;
        if (value == null || value.target() == null) {
            return DEFAULT_IDLE_TIMEOUT_SECONDS;
        }
        try {
            int seconds = Integer.parseInt(value.target().trim());
            return seconds < 0 || seconds > MAX_IDLE_TIMEOUT_SECONDS ? DEFAULT_IDLE_TIMEOUT_SECONDS : seconds;
        } catch (NumberFormatException e) {
            return DEFAULT_IDLE_TIMEOUT_SECONDS;
        }
    }

    static Set<UUID> disabledDevicesOf(GestureBindingDocument document) {
        Set<UUID> ids = new LinkedHashSet<>();
        if (document == null) {
            return ids;
        }
        for (String key : document.getEntries().keySet()) {
            UUID id = key.startsWith(DISABLED_DEVICE_PREFIX)
                    ? parseUuid(key.substring(DISABLED_DEVICE_PREFIX.length())) : null;
            if (id != null) {
                ids.add(id);
            }
        }
        return ids;
    }

    private static UUID parseUuid(String raw) {
        try {
            return raw != null ? UUID.fromString(raw.trim()) : null;
        } catch (IllegalArgumentException e) {
            return null;
        }
    }

    private static String typeName(String type) {
        return GestureCatalog.DEVICE_TYPES.stream().filter(t -> t.code().equals(type))
                .map(GestureCatalog.Context::nameVi).findFirst().orElse(type);
    }

    /**
     * Validate the full shortcut list. A gesture must exist, not be reserved, be doable by the given hand(s)
     * and not be used by the default gestures (alone or inside a combo), EXCEPT single-hand SELECT_DEVICE
     * shortcuts may override the 5 left-hand device-selection defaults (displacing that type's default device(s)
     * so they become unassigned and can get their own gesture); actions are shortcut actions whose target exists
     * in the home (a device must not still be reachable with an active default gesture); one gesture and one
     * target-action pair map to a single shortcut; a hand gesture used in a combo cannot also be a shortcut on its own.
     */
    static GestureBindingDocument validate(List<GestureShortcutItemRequest> items, Supplier<TargetIndex> index) {
        record ParsedItem(String key, GestureCatalog.Action action, String rawTarget) {
        }
        List<ParsedItem> parsed = new ArrayList<>();
        Set<String> overriddenTypes = new HashSet<>();

        for (GestureShortcutItemRequest item : items) {
            if (item == null || item.gesture() == null || item.gesture().isBlank()) {
                throw invalid("Thiếu mã cử chỉ");
            }
            if (item.action() == null || item.action().isBlank() || "NONE".equalsIgnoreCase(item.action().trim())) {
                continue;
            }
            String hand = item.hand() == null || item.hand().isBlank()
                    ? GestureCatalog.RIGHT : item.hand().trim().toUpperCase(Locale.ROOT);
            String actionCode = item.action().trim().toUpperCase(Locale.ROOT);
            boolean allowLeftSelectOverride = "SELECT_DEVICE".equals(actionCode);
            String key = normalizeKey(hand, item.gesture().trim().toUpperCase(Locale.ROOT), allowLeftSelectOverride);
            if (!GestureCatalog.SHORTCUT_ACTIONS.contains(actionCode)) {
                throw invalid("Hành động không dùng được cho phím tắt: " + actionCode);
            }
            GestureCatalog.Action action = GestureCatalog.ACTION_BY_CODE.get(actionCode);
            if (allowLeftSelectOverride) {
                String overriddenType = GestureCatalog.defaultSelectTypeFor(key);
                if (overriddenType != null) {
                    overriddenTypes.add(overriddenType);
                }
            }
            parsed.add(new ParsedItem(key, action, item.target()));
        }

        Map<String, GestureBindingDocument.Value> result = new LinkedHashMap<>();
        Map<String, String> keyByTarget = new LinkedHashMap<>();
        TargetIndex effective = null;
        for (ParsedItem item : parsed) {
            if (effective == null) {
                TargetIndex base = index.get();
                effective = indexWith(base, base.disabledDevices(), overriddenTypes);
            }
            String target = validateTarget(item.action(), item.rawTarget(), effective);
            GestureBindingDocument.Value value = new GestureBindingDocument.Value(item.action().code(), target);

            GestureBindingDocument.Value existing = result.get(item.key());
            if (existing != null && !existing.equals(value)) {
                throw invalid("Cử chỉ " + describe(item.key()) + " đã được gán cho một phím tắt khác");
            }
            String previousKey = keyByTarget.putIfAbsent(item.action().code() + "|" + target, item.key());
            if (previousKey != null && !previousKey.equals(item.key())) {
                throw invalid(effective.nameOf(item.action().targetKind(), target) + " đã có cử chỉ " + describe(previousKey));
            }
            result.put(item.key(), value);
        }

        for (String key : result.keySet()) {
            String[] parts = GestureCatalog.splitKey(key);
            if (!GestureCatalog.COMBO.equals(parts[0])) {
                continue;
            }
            String[] combo = GestureCatalog.splitCombo(parts[1]);
            for (String single : List.of(GestureCatalog.key(GestureCatalog.LEFT, combo[0]),
                    GestureCatalog.key(GestureCatalog.RIGHT, combo[1]))) {
                if (result.containsKey(single)) {
                    throw invalid("Cử chỉ " + describe(single) + " đã là một phím tắt riêng, không dùng trong cử chỉ kết hợp "
                            + describe(key));
                }
            }
        }
        return new GestureBindingDocument(result);
    }

    private static String normalizeKey(String hand, String rawGesture, boolean allowLeftSelectOverride) {
        if (!GestureCatalog.HANDS.contains(hand)) {
            throw invalid("Tay không hợp lệ: " + hand);
        }
        if (GestureCatalog.COMBO.equals(hand)) {
            String[] parts = GestureCatalog.splitCombo(rawGesture);
            if (parts == null) {
                throw invalid("Cử chỉ kết hợp phải có dạng TRÁI+PHẢI: " + rawGesture);
            }
            GestureCatalog.Gesture left = checkGesture(GestureCatalog.LEFT, GestureCatalog.canonicalGesture(parts[0]), false);
            GestureCatalog.Gesture right = checkGesture(GestureCatalog.RIGHT, GestureCatalog.canonicalGesture(parts[1]), false);
            if (!left.isStaticOneHand() || !right.isStaticOneHand()) {
                throw invalid("Cử chỉ kết hợp chỉ dùng cử chỉ tĩnh một tay");
            }
            return GestureCatalog.key(GestureCatalog.COMBO, GestureCatalog.combo(left.code(), right.code()));
        }
        GestureCatalog.Gesture gesture = checkGesture(hand, GestureCatalog.canonicalGesture(rawGesture), allowLeftSelectOverride);
        return GestureCatalog.key(hand, gesture.code());
    }

    private static GestureCatalog.Gesture checkGesture(String hand, String code, boolean allowLeftSelectOverride) {
        GestureCatalog.Gesture gesture = GestureCatalog.GESTURE_BY_CODE.get(code);
        if (gesture == null) {
            throw invalid("Cử chỉ không tồn tại trong danh mục: " + code);
        }
        if (gesture.reserved()) {
            throw invalid("Cử chỉ " + gesture.nameVi() + " là cử chỉ hệ thống, không thể gán (" + gesture.reservedReason() + ")");
        }
        if (!gesture.hands().contains(hand)) {
            throw invalid("Cử chỉ " + gesture.nameVi() + " không thực hiện được bằng " + handName(hand));
        }
        String key = GestureCatalog.key(hand, code);
        if (GestureCatalog.DEFAULT_GESTURE_KEYS.contains(key)
                && !(allowLeftSelectOverride && GestureCatalog.DEFAULT_LEFT_SELECT_KEYS.contains(key))) {
            throw invalid("Cử chỉ " + gesture.nameVi() + " (" + handName(hand) + ") đang dùng cho điều khiển mặc định");
        }
        return gesture;
    }

    private static String validateTarget(GestureCatalog.Action action, String rawTarget, TargetIndex idx) {
        if (rawTarget == null || rawTarget.isBlank()) {
            throw invalid("Hành động " + action.nameVi() + " cần chọn đối tượng");
        }
        UUID id;
        try {
            id = UUID.fromString(rawTarget.trim());
        } catch (IllegalArgumentException e) {
            throw invalid("Mã đối tượng không hợp lệ: " + rawTarget);
        }
        switch (action.targetKind()) {
            case GestureCatalog.TARGET_DEVICE -> {
                Device device = idx.devices().get(id);
                if (device == null) {
                    throw invalid("Thiết bị (điều khiển được bằng cử chỉ) không tồn tại trong nhà này: " + id);
                }
                if (idx.disabledDevices().contains(id)) {
                    throw invalid(device.getName() + " đang tắt điều khiển bằng cử chỉ");
                }
                if (idx.defaultDevices().contains(id)) {
                    throw invalid(device.getName() + " đã có cử chỉ mặc định");
                }
            }
            case GestureCatalog.TARGET_SCENE -> {
                if (!idx.scenes().containsKey(id)) {
                    throw invalid("Kịch bản không tồn tại trong nhà này: " + id);
                }
            }
            case GestureCatalog.TARGET_GROUP -> {
                if (!idx.groups().containsKey(id)) {
                    throw invalid("Nhóm thiết bị không tồn tại trong nhà này: " + id);
                }
            }
            default -> throw invalid("Hành động không dùng được cho phím tắt: " + action.code());
        }
        return id.toString();
    }

    private static String handName(String hand) {
        return switch (hand) {
            case GestureCatalog.LEFT -> "tay trái";
            case GestureCatalog.BOTH -> "hai tay";
            case GestureCatalog.COMBO -> "kết hợp hai tay";
            default -> "tay phải";
        };
    }

    /** "LEFT:FIST" -> "Nắm tay (tay trái)", "COMBO:FIST+ROCK" -> "Nắm tay + Dấu Rock (kết hợp hai tay)". */
    private static String describe(String key) {
        String[] parts = GestureCatalog.splitKey(key);
        String[] combo = GestureCatalog.COMBO.equals(parts[0]) ? GestureCatalog.splitCombo(parts[1]) : null;
        String name = combo != null ? nameOf(combo[0]) + " + " + nameOf(combo[1]) : nameOf(parts[1]);
        return name + " (" + handName(parts[0]) + ")";
    }

    private static String nameOf(String code) {
        GestureCatalog.Gesture gesture = GestureCatalog.GESTURE_BY_CODE.get(code);
        return gesture != null ? gesture.nameVi() : code;
    }

    /**
     * Gesture-controllable devices (ordered by type in finger order, then by the order they were added),
     * the devices reachable with the default gestures, scenes and groups of a home.
     */
    record TargetIndex(Map<UUID, Device> devices, Set<UUID> defaultDevices, Set<UUID> disabledDevices,
                       Map<UUID, String> scenes, Map<UUID, String> groups) {
        String nameOf(String kind, String target) {
            UUID id;
            try {
                id = UUID.fromString(target);
            } catch (IllegalArgumentException | NullPointerException e) {
                return null;
            }
            return switch (kind) {
                case GestureCatalog.TARGET_DEVICE -> devices.containsKey(id) ? devices.get(id).getName() : null;
                case GestureCatalog.TARGET_SCENE -> scenes.get(id);
                case GestureCatalog.TARGET_GROUP -> groups.get(id);
                default -> null;
            };
        }
    }

    private static final List<String> TYPE_ORDER = GestureCatalog.DEVICE_TYPES.stream()
            .map(GestureCatalog.Context::code).toList();

    private TargetIndex loadIndex(UUID homeId) {
        Set<UUID> disabled = bindingRepository.findByHomeIdAndContext(homeId, SETTINGS_CONTEXT)
                .map(row -> disabledDevicesOf(row.getBindings())).orElseGet(Set::of);
        Set<String> overriddenTypes = bindingRepository.findByHomeIdAndContext(homeId, SHORTCUTS_CONTEXT)
                .map(row -> overriddenTypesOf(row.getBindings())).orElseGet(Set::of);
        List<Device> sorted = deviceRepository.findByHomeIdWithRoomAndNode(homeId).stream()
                .filter(d -> !d.isDeleted() && GestureCatalog.gestureType(d.getDeviceType()) != null)
                .sorted(Comparator
                        .comparingInt((Device d) -> TYPE_ORDER.indexOf(GestureCatalog.gestureType(d.getDeviceType())))
                        .thenComparing(Device::getCreatedAt, Comparator.nullsLast(Comparator.<OffsetDateTime>naturalOrder()))
                        .thenComparing(d -> d.getId().toString()))
                .toList();
        Map<UUID, Device> devices = new LinkedHashMap<>();
        sorted.forEach(d -> devices.put(d.getId(), d));
        Set<UUID> disabledHere = new HashSet<>(disabled);
        disabledHere.retainAll(devices.keySet());  // ignore devices deleted since
        Map<UUID, String> scenes = new LinkedHashMap<>();
        sceneRepository.findAllByHomeIdOrderByNameAsc(homeId).forEach((Scene s) -> scenes.put(s.getId(), s.getName()));
        Map<UUID, String> groups = new LinkedHashMap<>();
        deviceGroupRepository.findByHomeIdOrderByName(homeId).forEach((DeviceGroup g) -> groups.put(g.getId(), g.getName()));
        return indexWith(new TargetIndex(devices, Set.of(), Set.of(), scenes, groups), disabledHere, overriddenTypes);
    }

    private static Set<String> overriddenTypesOf(GestureBindingDocument document) {
        return document == null ? Set.of() : overriddenTypesOf(document.getEntries());
    }

    private static Set<String> overriddenTypesOf(Map<String, GestureBindingDocument.Value> entries) {
        if (entries == null || entries.isEmpty()) {
            return Set.of();
        }
        Set<String> types = new HashSet<>();
        entries.forEach((key, value) -> {
            if (value != null && "SELECT_DEVICE".equals(value.action())) {
                String type = GestureCatalog.defaultSelectTypeFor(key);
                if (type != null) {
                    types.add(type);
                }
            }
        });
        return types;
    }

    /**
     * The index with [disabled] devices excluded from gesture control and the default devices recomputed:
     * every enabled light is reachable (1 finger + FINGER_GUN); other selectable types: the first enabled device
     * added — unless that type's left-hand default gesture was overridden by a SELECT_DEVICE shortcut in
     * [overriddenTypes]. Types without a finger (water pump, rolling door) have no default device.
     */
    private static TargetIndex indexWith(TargetIndex index, Set<UUID> disabled, Set<String> overriddenTypes) {
        Set<UUID> defaults = new HashSet<>();
        Set<String> typesWithDefault = new HashSet<>();
        Set<String> selectable = GestureCatalog.selectableTypes();
        for (Device d : index.devices().values()) {
            if (disabled.contains(d.getId())) {
                continue;
            }
            String type = GestureCatalog.gestureType(d.getDeviceType());
            if (selectable.contains(type) && !overriddenTypes.contains(type)
                    && ("LIGHT".equals(type) || typesWithDefault.add(type))) {
                defaults.add(d.getId());
            }
        }
        return new TargetIndex(index.devices(), defaults, Set.copyOf(disabled), index.scenes(), index.groups());
    }

    /** Loads the home's targets at most once per request, and only when needed. */
    private Supplier<TargetIndex> lazyIndex(UUID homeId) {
        return new Supplier<>() {
            private TargetIndex value;

            @Override
            public TargetIndex get() {
                if (value == null) {
                    value = loadIndex(homeId);
                }
                return value;
            }
        };
    }

    private static HomeGestureShortcutsResponse toResponse(UUID homeId, boolean canEdit, GestureBindingDocument document,
                                                           OffsetDateTime updatedAt, Supplier<TargetIndex> index) {
        Map<String, GestureBindingDocument.Value> entries = document != null ? document.getEntries() : Map.of();
        List<GestureShortcutItemResponse> items = new ArrayList<>();
        entries.forEach((key, value) -> {
            String[] parts = GestureCatalog.splitKey(key);
            GestureCatalog.Action action = GestureCatalog.ACTION_BY_CODE.get(value.action());
            String targetName = action != null && value.target() != null
                    ? index.get().nameOf(action.targetKind(), value.target()) : null;
            items.add(new GestureShortcutItemResponse(parts[1], parts[0], value.action(), value.target(), targetName));
        });
        return new HomeGestureShortcutsResponse(homeId, canEdit, items, updatedAt);
    }

    private static AppException invalid(String message) {
        return new AppException(ErrorCode.GESTURE_SHORTCUT_INVALID, message);
    }
}
