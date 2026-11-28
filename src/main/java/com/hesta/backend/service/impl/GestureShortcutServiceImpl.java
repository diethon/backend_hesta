package com.hesta.backend.service.impl;

import com.hesta.backend.dto.request.GestureShortcutItemRequest;
import com.hesta.backend.dto.request.GestureShortcutsUpdateRequest;
import com.hesta.backend.dto.response.GestureCatalogResponse;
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
import java.util.HashSet;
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
                        index.defaultDevices().contains(d.getId())))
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

    /**
     * Validate the full shortcut list. A gesture must exist, not be reserved, be doable by the given hand(s)
     * and not be used by the default gestures (alone or inside a combo); actions are shortcut actions whose
     * target exists in the home (a device must not already be reachable with the default gestures);
     * one gesture and one target-action pair map to a single shortcut; a hand gesture used in a combo cannot
     * also be a shortcut on its own.
     */
    static GestureBindingDocument validate(List<GestureShortcutItemRequest> items, Supplier<TargetIndex> index) {
        Map<String, GestureBindingDocument.Value> result = new LinkedHashMap<>();
        Map<String, String> keyByTarget = new LinkedHashMap<>();
        for (GestureShortcutItemRequest item : items) {
            if (item == null || item.gesture() == null || item.gesture().isBlank()) {
                throw invalid("Thiếu mã cử chỉ");
            }
            if (item.action() == null || item.action().isBlank() || "NONE".equalsIgnoreCase(item.action().trim())) {
                continue;
            }
            String hand = item.hand() == null || item.hand().isBlank()
                    ? GestureCatalog.RIGHT : item.hand().trim().toUpperCase(Locale.ROOT);
            String key = normalizeKey(hand, item.gesture().trim().toUpperCase(Locale.ROOT));
            String actionCode = item.action().trim().toUpperCase(Locale.ROOT);
            if (!GestureCatalog.SHORTCUT_ACTIONS.contains(actionCode)) {
                throw invalid("Hành động không dùng được cho phím tắt: " + actionCode);
            }
            GestureCatalog.Action action = GestureCatalog.ACTION_BY_CODE.get(actionCode);
            String target = validateTarget(action, item.target(), index);
            GestureBindingDocument.Value value = new GestureBindingDocument.Value(actionCode, target);

            GestureBindingDocument.Value existing = result.get(key);
            if (existing != null && !existing.equals(value)) {
                throw invalid("Cử chỉ " + describe(key) + " đã được gán cho một phím tắt khác");
            }
            String previousKey = keyByTarget.putIfAbsent(actionCode + "|" + target, key);
            if (previousKey != null && !previousKey.equals(key)) {
                throw invalid(index.get().nameOf(action.targetKind(), target) + " đã có cử chỉ " + describe(previousKey));
            }
            result.put(key, value);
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

    private static String normalizeKey(String hand, String rawGesture) {
        if (!GestureCatalog.HANDS.contains(hand)) {
            throw invalid("Tay không hợp lệ: " + hand);
        }
        if (GestureCatalog.COMBO.equals(hand)) {
            String[] parts = GestureCatalog.splitCombo(rawGesture);
            if (parts == null) {
                throw invalid("Cử chỉ kết hợp phải có dạng TRÁI+PHẢI: " + rawGesture);
            }
            GestureCatalog.Gesture left = checkGesture(GestureCatalog.LEFT, GestureCatalog.canonicalGesture(parts[0]));
            GestureCatalog.Gesture right = checkGesture(GestureCatalog.RIGHT, GestureCatalog.canonicalGesture(parts[1]));
            if (!left.isStaticOneHand() || !right.isStaticOneHand()) {
                throw invalid("Cử chỉ kết hợp chỉ dùng cử chỉ tĩnh một tay");
            }
            return GestureCatalog.key(GestureCatalog.COMBO, GestureCatalog.combo(left.code(), right.code()));
        }
        GestureCatalog.Gesture gesture = checkGesture(hand, GestureCatalog.canonicalGesture(rawGesture));
        return GestureCatalog.key(hand, gesture.code());
    }

    private static GestureCatalog.Gesture checkGesture(String hand, String code) {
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
        if (GestureCatalog.DEFAULT_GESTURE_KEYS.contains(GestureCatalog.key(hand, code))) {
            throw invalid("Cử chỉ " + gesture.nameVi() + " (" + handName(hand) + ") đang dùng cho điều khiển mặc định");
        }
        return gesture;
    }

    private static String validateTarget(GestureCatalog.Action action, String rawTarget, Supplier<TargetIndex> index) {
        if (rawTarget == null || rawTarget.isBlank()) {
            throw invalid("Hành động " + action.nameVi() + " cần chọn đối tượng");
        }
        UUID id;
        try {
            id = UUID.fromString(rawTarget.trim());
        } catch (IllegalArgumentException e) {
            throw invalid("Mã đối tượng không hợp lệ: " + rawTarget);
        }
        TargetIndex idx = index.get();
        switch (action.targetKind()) {
            case GestureCatalog.TARGET_DEVICE -> {
                Device device = idx.devices().get(id);
                if (device == null) {
                    throw invalid("Thiết bị (điều khiển được bằng cử chỉ) không tồn tại trong nhà này: " + id);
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
    record TargetIndex(Map<UUID, Device> devices, Set<UUID> defaultDevices, Map<UUID, String> scenes,
                       Map<UUID, String> groups) {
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
        List<Device> sorted = deviceRepository.findByHomeIdWithRoomAndNode(homeId).stream()
                .filter(d -> !d.isDeleted() && GestureCatalog.gestureType(d.getDeviceType()) != null)
                .sorted(Comparator
                        .comparingInt((Device d) -> TYPE_ORDER.indexOf(GestureCatalog.gestureType(d.getDeviceType())))
                        .thenComparing(Device::getCreatedAt, Comparator.nullsLast(Comparator.<OffsetDateTime>naturalOrder()))
                        .thenComparing(d -> d.getId().toString()))
                .toList();
        Map<UUID, Device> devices = new LinkedHashMap<>();
        Set<UUID> defaults = new HashSet<>();
        Set<String> typesWithDefault = new HashSet<>();
        Set<String> selectable = GestureCatalog.selectableTypes();
        for (Device d : sorted) {
            devices.put(d.getId(), d);
            String type = GestureCatalog.gestureType(d.getDeviceType());
            // Every light is reachable (1 finger + FINGER_GUN); other selectable types: the first device added.
            // Types without a finger (water pump) have no default device.
            if (selectable.contains(type) && ("LIGHT".equals(type) || typesWithDefault.add(type))) {
                defaults.add(d.getId());
            }
        }
        Map<UUID, String> scenes = new LinkedHashMap<>();
        sceneRepository.findAllByHomeIdOrderByNameAsc(homeId).forEach((Scene s) -> scenes.put(s.getId(), s.getName()));
        Map<UUID, String> groups = new LinkedHashMap<>();
        deviceGroupRepository.findByHomeIdOrderByName(homeId).forEach((DeviceGroup g) -> groups.put(g.getId(), g.getName()));
        return new TargetIndex(devices, defaults, scenes, groups);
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
