package com.hesta.backend.service;

import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.function.Function;
import java.util.stream.Collectors;

/**
 * Gesture AI catalog: gestures the perception service can recognize, the fixed default gestures
 * (left hand 1-5 fingers selects the device, right hand controls it) and the actions users can bind
 * to their own gestures (shortcuts).
 *
 * <p>A gesture is keyed by who performs it: "RIGHT:ROCK", "LEFT:FIST", "BOTH:HAND_HEART" (two-hand
 * gesture) or "COMBO:FIST+PINKY_UP" (left-hand + right-hand static gestures held together).
 * MUST stay in sync with {@code smarthome-perception-service/app/intent/catalog.py}
 * (checked by that service's {@code tests/test_catalog_sync.py}).
 */
public final class GestureCatalog {

    public static final String GLOBAL = "GLOBAL";
    public static final String RIGHT = "RIGHT";
    public static final String LEFT = "LEFT";
    public static final String BOTH = "BOTH";
    public static final String COMBO = "COMBO";
    public static final List<String> HANDS = List.of(RIGHT, LEFT, BOTH, COMBO);

    /** What the target of an action refers to. */
    public static final String TARGET_NONE = "NONE";
    public static final String TARGET_DEVICE_TYPE = "DEVICE_TYPE";
    public static final String TARGET_DEVICE = "DEVICE";
    public static final String TARGET_SCENE = "SCENE";
    public static final String TARGET_GROUP = "GROUP";

    public record Gesture(String code, String nameVi, String descriptionVi, String category,
                          List<String> sources, boolean reserved, String reservedReason) {
        /** Who can perform it: trajectories are only tracked for the right hand. */
        public List<String> hands() {
            if (S1.equals(category)) {
                return List.of(RIGHT, LEFT);
            }
            return D1.equals(category) ? List.of(RIGHT) : List.of(BOTH);
        }

        public boolean isStaticOneHand() {
            return S1.equals(category);
        }
    }

    public record Action(String code, String nameVi, Set<String> contexts, String targetKind) {
    }

    public record Context(String code, String nameVi) {
    }

    /** One binding: action plus an optional target (device type, device id, scene id or group id). */
    public record Binding(String action, String target) {
        public static Binding of(String action) {
            return new Binding(action, null);
        }
    }

    private static final String S1 = "STATIC_ONE_HAND";
    private static final String S2 = "STATIC_TWO_HAND";
    private static final String D1 = "DYNAMIC_ONE_HAND";
    private static final String D2 = "DYNAMIC_TWO_HAND";

    public static final List<Gesture> GESTURES = List.of(
            g("OPEN_PALM", "Xòe bàn tay", "Năm ngón duỗi, lòng bàn tay hướng camera.", S1, "MEDIAPIPE", "HAGRID"),
            g("FIST", "Nắm tay", "Các ngón khép thành nắm đấm.", S1, "MEDIAPIPE", "HAGRID"),
            g("THUMBS_UP", "Ngón cái hướng lên", "Ngón cái chỉ lên, các ngón khác khép.", S1, "MEDIAPIPE", "HAGRID"),
            g("THUMBS_DOWN", "Ngón cái hướng xuống", "Ngón cái chỉ xuống, các ngón khác khép.", S1, "MEDIAPIPE", "HAGRID"),
            g("THUMB_LEFT", "Ngón cái chỉ trái", "Ngón cái chỉ ngang sang trái màn hình, các ngón khác khép.", S1, "SYNA"),
            g("THUMB_RIGHT", "Ngón cái chỉ phải", "Ngón cái chỉ ngang sang phải màn hình, các ngón khác khép.", S1, "SYNA"),
            g("POINTING", "Chỉ ngón trỏ", "Chỉ ngón trỏ duỗi (1 ngón).", S1, "MEDIAPIPE", "HAGRID"),
            g("TWO_FINGERS", "Hai ngón / chữ V", "Ngón trỏ và ngón giữa duỗi.", S1, "MEDIAPIPE", "HAGRID"),
            g("THREE_FINGERS", "Ba ngón", "Ngón trỏ, giữa, áp út duỗi.", S1, "HAGRID"),
            g("FOUR_FINGERS", "Bốn ngón", "Bốn ngón duỗi, ngón cái khép.", S1, "HAGRID"),
            g("PINKY_UP", "Giơ ngón út", "Chỉ ngón út duỗi.", S1, "HAGRID"),
            g("SHAKA", "Dấu Shaka / gọi điện", "Ngón cái và ngón út duỗi.", S1, "HAGRID"),
            g("ROCK", "Dấu Rock", "Ngón trỏ và ngón út duỗi, ngón cái khép.", S1, "HAGRID"),
            g("ILOVEYOU", "Dấu I Love You", "Ngón cái, ngón trỏ và ngón út duỗi.", S1, "MEDIAPIPE"),
            g("FINGER_GUN", "Hình chữ L / súng", "Ngón cái và ngón trỏ duỗi tạo góc vuông.", S1, "HAGRID"),
            g("PINCH", "Chụm ngón", "Đầu ngón cái và ngón trỏ chạm nhau, các ngón khác khép.", S1, "SYNA"),
            reserved("OK_SIGN", "Dấu OK", "Ngón cái và ngón trỏ tạo vòng tròn.", S1,
                    "Dùng để xác nhận / thoát chế độ chỉnh độ sáng, màu, hẹn giờ, âm lượng TV và là nút OK của TV.", "HAGRID"),
            g("HAND_HEART", "Tạo hình trái tim", "Hai tay chạm đầu ngón cái và ngón trỏ tạo hình trái tim.", S2, "HAGRID"),
            g("SWIPE_LEFT", "Vuốt sang trái", "Vuốt nhanh tay phải từ phải sang trái.", D1, "JESTER"),
            g("SWIPE_RIGHT", "Vuốt sang phải", "Vuốt nhanh tay phải từ trái sang phải.", D1, "JESTER"),
            g("MOVE_UP", "Vuốt lên", "Di chuyển tay nhanh lên trên.", D1, "JESTER"),
            g("MOVE_DOWN", "Vuốt xuống", "Di chuyển tay nhanh xuống dưới.", D1, "JESTER"),
            g("PUSH_FORWARD", "Đẩy tay tới", "Đẩy bàn tay về phía camera.", D1, "JESTER"),
            g("PULL_BACK", "Kéo tay lui", "Kéo bàn tay ra xa camera.", D1, "JESTER"),
            g("WAVE", "Vẫy tay", "Vẫy tay qua lại 1-2 lần.", D1, "SYNA"),
            g("DOUBLE_WAVE", "Vẫy tay nhiều lần", "Vẫy tay qua lại từ 2 lượt trở lên.", D1, "SYNA"),
            g("CIRCLE_CW", "Vẽ vòng tròn thuận chiều", "Đầu ngón trỏ vẽ vòng tròn theo chiều kim đồng hồ.", D1, "JESTER", "SYNA"),
            g("CIRCLE_CCW", "Vẽ vòng tròn ngược chiều", "Đầu ngón trỏ vẽ vòng tròn ngược chiều kim đồng hồ.", D1, "JESTER", "SYNA"),
            g("HANDS_APART", "Kéo hai tay ra xa", "Hai tay cùng lúc di chuyển ra xa nhau (zoom in).", D2, "JESTER", "SYNA"),
            g("HANDS_TOGETHER", "Kéo hai tay lại gần", "Hai tay cùng lúc di chuyển lại gần nhau (zoom out).", D2, "JESTER", "SYNA")
    );

    /** Recognizer names that are physically the same gesture as a catalog entry. */
    public static final Map<String, String> ALIASES = Map.of(
            "VICTORY", "TWO_FINGERS",
            "ONE_FINGER", "POINTING",
            "FIVE_FINGERS", "OPEN_PALM",
            "SWIPE_UP", "MOVE_UP",
            "SWIPE_DOWN", "MOVE_DOWN",
            "FINGERS_2", "TWO_FINGERS",
            "FINGERS_3", "THREE_FINGERS",
            "FINGERS_4", "FOUR_FINGERS"
    );

    /**
     * Device types the gesture system controls, in left-hand finger order (1 Đèn, 2 Điều hòa, 3 Quạt,
     * 4 Rèm, 5 TV). The rolling door and the water pump have no finger: they are selected with a user shortcut.
     */
    public static final List<Context> DEVICE_TYPES = List.of(
            new Context("LIGHT", "Đèn"),
            new Context("AC", "Điều hòa"),
            new Context("FAN", "Quạt"),
            new Context("CURTAIN", "Rèm"),
            new Context("TV", "TV"),
            new Context("ROLLING_DOOR", "Cửa cuốn"),
            new Context("WATER_PUMP", "Máy bơm nước")
    );

    public static final List<Context> CONTEXTS = java.util.stream.Stream.concat(
            java.util.stream.Stream.of(new Context(GLOBAL, "Chung (mọi thiết bị)")),
            DEVICE_TYPES.stream()).toList();

    public static final Set<String> CONTEXT_CODES = CONTEXTS.stream()
            .map(Context::code).collect(Collectors.toUnmodifiableSet());
    public static final Set<String> DEVICE_TYPE_CODES = DEVICE_TYPES.stream()
            .map(Context::code).collect(Collectors.toUnmodifiableSet());

    private static final Set<String> ALL = CONTEXT_CODES;
    private static final Set<String> POWER_DEVICES = Set.of("LIGHT", "AC", "FAN", "TV", "WATER_PUMP");
    private static final Set<String> OPENABLE_DEVICES = Set.of("ROLLING_DOOR", "CURTAIN");

    public static final List<Action> ACTIONS = List.of(
            // Selection / navigation
            new Action("SELECT_TYPE", "Chọn loại thiết bị", ALL, TARGET_DEVICE_TYPE),
            new Action("SELECT_DEVICE", "Chọn thiết bị cụ thể", ALL, TARGET_DEVICE),
            new Action("DEVICE_NEXT", "Thiết bị cùng loại tiếp theo", ALL, TARGET_NONE),
            new Action("DEVICE_PREV", "Thiết bị cùng loại trước đó", ALL, TARGET_NONE),
            // Scenes / groups
            new Action("RUN_SCENE", "Chạy kịch bản", ALL, TARGET_SCENE),
            new Action("GROUP_ON", "Bật nhóm thiết bị", ALL, TARGET_GROUP),
            new Action("GROUP_OFF", "Tắt nhóm thiết bị", ALL, TARGET_GROUP),
            // The selected device
            new Action("POWER_ON", "Bật", POWER_DEVICES, TARGET_NONE),
            new Action("POWER_OFF", "Tắt", POWER_DEVICES, TARGET_NONE),
            new Action("BRIGHTNESS_MODE", "Vào chế độ chỉnh độ sáng", Set.of("LIGHT"), TARGET_NONE),
            new Action("COLOR_MODE", "Vào chế độ chỉnh màu RGB", Set.of("LIGHT"), TARGET_NONE),
            new Action("TEMP_UP", "Tăng nhiệt độ 1°C", Set.of("AC"), TARGET_NONE),
            new Action("TEMP_DOWN", "Giảm nhiệt độ 1°C", Set.of("AC"), TARGET_NONE),
            new Action("MODE_NEXT", "Chế độ tiếp theo (AUTO→COOL→DRY→HEAT)", Set.of("AC"), TARGET_NONE),
            new Action("MODE_PREV", "Chế độ trước đó", Set.of("AC"), TARGET_NONE),
            new Action("SWING_TOGGLE", "Bật/tắt swing", Set.of("AC"), TARGET_NONE),
            new Action("FAN_SPEED_NEXT", "Tốc độ quạt AC tiếp theo", Set.of("AC"), TARGET_NONE),
            new Action("FAN_SPEED_PREV", "Tốc độ quạt AC trước đó", Set.of("AC"), TARGET_NONE),
            new Action("TIMER_SETUP", "Vào chế độ hẹn giờ tắt", Set.of("AC"), TARGET_NONE),
            new Action("OPEN", "Mở", OPENABLE_DEVICES, TARGET_NONE),
            new Action("CLOSE", "Đóng", OPENABLE_DEVICES, TARGET_NONE),
            new Action("STOP", "Dừng", OPENABLE_DEVICES, TARGET_NONE),
            new Action("TV_NAV_MODE", "Vào chế độ phím điều hướng TV (lên/xuống/trái/phải/OK)", Set.of("TV"), TARGET_NONE),
            new Action("TV_VOLUME_MODE", "Vào chế độ chỉnh âm lượng TV", Set.of("TV"), TARGET_NONE)
    );

    /** Actions users can bind to their own gestures (shortcuts). */
    public static final List<String> SHORTCUT_ACTIONS = List.of("SELECT_DEVICE", "RUN_SCENE", "GROUP_ON", "GROUP_OFF");

    public static final Map<String, Gesture> GESTURE_BY_CODE = GESTURES.stream()
            .collect(Collectors.toUnmodifiableMap(Gesture::code, Function.identity()));
    public static final Map<String, Action> ACTION_BY_CODE = ACTIONS.stream()
            .collect(Collectors.toUnmodifiableMap(Action::code, Function.identity()));

    /** Backend {@code devices.device_type} values -> gesture device type. */
    public static final Map<String, String> BACKEND_TYPE_MAP = Map.ofEntries(
            Map.entry("LIGHT", "LIGHT"), Map.entry("LED", "LIGHT"), Map.entry("LED_RGB", "LIGHT"),
            Map.entry("RGB", "LIGHT"), Map.entry("LED_STRIP", "LIGHT"), Map.entry("BULB", "LIGHT"),
            Map.entry("AC", "AC"), Map.entry("AIR_CONDITIONER", "AC"),
            Map.entry("FAN", "FAN"),
            Map.entry("ROLLING_DOOR", "ROLLING_DOOR"),
            Map.entry("TV", "TV"), Map.entry("SMART_TV", "TV"),
            // The GATE motor was repurposed as the curtain
            Map.entry("CURTAIN", "CURTAIN"), Map.entry("BLIND", "CURTAIN"), Map.entry("GATE", "CURTAIN"),
            Map.entry("WATER_PUMP", "WATER_PUMP"), Map.entry("PUMP", "WATER_PUMP")
    );

    public static final Map<String, Map<String, Binding>> DEFAULT_BINDINGS = buildDefaults();

    /** Both hands showing SHAKA turn gesture control on (and off again): the system's start gesture. */
    public static final String ACTIVATION_GESTURE = "SHAKA";

    /**
     * Gestures used inside the continuous modes (brightness / TV arrows up/down) besides the default tables,
     * plus the left half of the start gesture (the right half is already a default: AC swing).
     */
    public static final List<String> MODE_GESTURE_KEYS = List.of(
            key(RIGHT, "MOVE_UP"), key(RIGHT, "MOVE_DOWN"), key(LEFT, ACTIVATION_GESTURE));

    /** "HAND:GESTURE" keys taken by the default gestures: users cannot use them in scene/group/combo shortcuts. */
    public static final Set<String> DEFAULT_GESTURE_KEYS = buildDefaultKeys();

    /**
     * Left-hand 1-5 finger selection keys (SELECT_TYPE in GLOBAL). A single-hand SELECT_DEVICE shortcut
     * may override one of these keys to bind a specific device in place of the default device(s) of that type.
     */
    public static final Set<String> DEFAULT_LEFT_SELECT_KEYS = DEFAULT_BINDINGS.get(GLOBAL).entrySet().stream()
            .filter(e -> LEFT.equals(splitKey(e.getKey())[0]) && "SELECT_TYPE".equals(e.getValue().action()))
            .map(Map.Entry::getKey)
            .collect(Collectors.toUnmodifiableSet());

    private GestureCatalog() {
    }

    public static String canonicalGesture(String code) {
        return ALIASES.getOrDefault(code, code);
    }

    public static String key(String hand, String gesture) {
        return hand + ":" + gesture;
    }

    public static String combo(String left, String right) {
        return left + "+" + right;
    }

    /** "FIST+PINKY_UP" -> [FIST, PINKY_UP], or null when it is not a two-part combo. */
    public static String[] splitCombo(String gesture) {
        String[] parts = gesture.split("\\+", -1);
        return parts.length == 2 && !parts[0].isEmpty() && !parts[1].isEmpty() ? parts : null;
    }

    /** "LEFT:FIST" -> [LEFT, FIST]; a bare gesture means the right hand (legacy format). */
    public static String[] splitKey(String key) {
        int idx = key.indexOf(':');
        return idx < 0 ? new String[]{RIGHT, key} : new String[]{key.substring(0, idx), key.substring(idx + 1)};
    }

    /** Gesture device type for a backend device type, or null when gestures cannot control it. */
    public static String gestureType(String backendType) {
        return backendType == null ? null : BACKEND_TYPE_MAP.get(backendType.trim().toUpperCase(Locale.ROOT));
    }

    /** Device types the left hand selects with the default gestures (the others need a shortcut). */
    public static Set<String> selectableTypes() {
        return DEFAULT_BINDINGS.get(GLOBAL).values().stream()
                .filter(b -> "SELECT_TYPE".equals(b.action()))
                .map(Binding::target)
                .collect(Collectors.toUnmodifiableSet());
    }

    /** Device type selected by default by a left-hand key (e.g. {@code LEFT:THREE_FINGERS -> FAN}), or null. */
    public static String defaultSelectTypeFor(String key) {
        if (!DEFAULT_LEFT_SELECT_KEYS.contains(key)) {
            return null;
        }
        Binding binding = DEFAULT_BINDINGS.get(GLOBAL).get(key);
        return binding != null && "SELECT_TYPE".equals(binding.action()) ? binding.target() : null;
    }

    public static String deviceTypeName(String code) {
        return DEVICE_TYPES.stream().filter(c -> c.code().equals(code)).map(Context::nameVi).findFirst().orElse(code);
    }

    private static Map<String, Map<String, Binding>> buildDefaults() {
        Map<String, String> power = ordered(
                "OPEN_PALM", "POWER_ON", "FOUR_FINGERS", "POWER_ON",
                "FIST", "POWER_OFF", "THUMBS_UP", "POWER_OFF", "PINCH", "POWER_OFF");
        Map<String, String> curtain = ordered(
                "OPEN_PALM", "OPEN", "FOUR_FINGERS", "OPEN",
                "FIST", "CLOSE", "THUMBS_UP", "CLOSE", "PINCH", "CLOSE", "POINTING", "STOP");

        Map<String, String> light = new LinkedHashMap<>(power);
        light.putAll(ordered("TWO_FINGERS", "BRIGHTNESS_MODE", "POINTING", "COLOR_MODE",
                "FINGER_GUN", "DEVICE_NEXT"));

        Map<String, String> ac = new LinkedHashMap<>(power);
        ac.putAll(ordered(
                "POINTING", "TEMP_UP", "TWO_FINGERS", "TEMP_DOWN",
                "CIRCLE_CW", "MODE_NEXT", "CIRCLE_CCW", "MODE_PREV",
                "SHAKA", "SWING_TOGGLE",
                "SWIPE_RIGHT", "FAN_SPEED_NEXT", "SWIPE_LEFT", "FAN_SPEED_PREV",
                "THREE_FINGERS", "TIMER_SETUP"));

        // TV: POINTING only enters the arrow-key mode, TWO_FINGERS the volume mode (perception service)
        Map<String, String> tv = new LinkedHashMap<>(power);
        tv.putAll(ordered("POINTING", "TV_NAV_MODE", "TWO_FINGERS", "TV_VOLUME_MODE"));

        // Left hand finger count selects the device: 1 Đèn, 2 Điều hòa, 3 Quạt, 4 Rèm, 5 TV
        Map<String, Binding> global = new LinkedHashMap<>();
        global.put(key(LEFT, "POINTING"), new Binding("SELECT_TYPE", "LIGHT"));
        global.put(key(LEFT, "TWO_FINGERS"), new Binding("SELECT_TYPE", "AC"));
        global.put(key(LEFT, "THREE_FINGERS"), new Binding("SELECT_TYPE", "FAN"));
        global.put(key(LEFT, "FOUR_FINGERS"), new Binding("SELECT_TYPE", "CURTAIN"));
        global.put(key(LEFT, "OPEN_PALM"), new Binding("SELECT_TYPE", "TV"));

        Map<String, Map<String, Binding>> defaults = new LinkedHashMap<>();
        defaults.put(GLOBAL, global);
        defaults.put("LIGHT", right(light));
        defaults.put("AC", right(ac));
        defaults.put("FAN", right(power));
        defaults.put("ROLLING_DOOR", right(curtain));
        defaults.put("TV", right(tv));
        defaults.put("CURTAIN", right(curtain));
        defaults.put("WATER_PUMP", right(power));
        defaults.replaceAll((ctx, table) -> Collections.unmodifiableMap(table));
        return Collections.unmodifiableMap(defaults);
    }

    private static Set<String> buildDefaultKeys() {
        Set<String> keys = new java.util.LinkedHashSet<>();
        DEFAULT_BINDINGS.values().forEach(table -> keys.addAll(table.keySet()));
        keys.addAll(MODE_GESTURE_KEYS);
        return Collections.unmodifiableSet(keys);
    }

    private static Map<String, Binding> right(Map<String, String> table) {
        Map<String, Binding> result = new LinkedHashMap<>();
        table.forEach((gesture, action) -> result.put(key(RIGHT, gesture), Binding.of(action)));
        return result;
    }

    private static Map<String, String> ordered(String... pairs) {
        Map<String, String> map = new LinkedHashMap<>();
        for (int i = 0; i < pairs.length; i += 2) {
            map.put(pairs[i], pairs[i + 1]);
        }
        return map;
    }

    private static Gesture g(String code, String name, String desc, String category, String... sources) {
        return new Gesture(code, name, desc, category, List.of(sources), false, null);
    }

    private static Gesture reserved(String code, String name, String desc, String category, String reason,
                                    String... sources) {
        return new Gesture(code, name, desc, category, List.of(sources), true, reason);
    }
}
