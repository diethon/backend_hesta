package com.hesta.backend.exception;

import lombok.Getter;
import org.springframework.http.HttpStatus;

@Getter
public enum ErrorCode {
    // Sensor reading validation (codes are part of the published mock-sensor contract)
    SENSOR_DEVICE_REQUIRED(1120, "Device ID is required", HttpStatus.BAD_REQUEST),
    SENSOR_METRIC_INVALID(1121, "Metric type must be non-blank and at most 50 characters", HttpStatus.BAD_REQUEST),
    SENSOR_VALUE_INVALID(1122, "Value must fit NUMERIC(10,3) without rounding", HttpStatus.BAD_REQUEST),
    SENSOR_UNIT_INVALID(1123, "Unit must be at most 20 characters", HttpStatus.BAD_REQUEST),
    SENSOR_TIME_INVALID(1124, "Observation time is required, with year 1-9999 and at most microsecond precision", HttpStatus.BAD_REQUEST),

    // Scene management
    HOME_NOT_FOUND(1100, "Home not found", HttpStatus.NOT_FOUND),
    SCENE_NOT_FOUND(1101, "Scene not found", HttpStatus.NOT_FOUND),
    NODE_NOT_FOUND(1103, "Edge node not found", HttpStatus.NOT_FOUND),
    DEVICE_NOT_FOUND(1102, "Device not found", HttpStatus.NOT_FOUND),
    SCENE_NAME_INVALID(1103, "Scene name must be between 1 and 150 characters", HttpStatus.BAD_REQUEST),
    SCENE_DESCRIPTION_INVALID(1104, "Scene description must not exceed 2000 characters", HttpStatus.BAD_REQUEST),
    SCENE_NAME_ALREADY_EXISTS(1105, "A scene with this name already exists in the home", HttpStatus.CONFLICT),
    SCENE_ACTION_NOT_FOUND(1106, "Scene action not found", HttpStatus.NOT_FOUND),
    SCENE_ACTION_ORDER_INVALID(1107, "Scene action order must be between 0 and 32767", HttpStatus.BAD_REQUEST),
    SCENE_ACTION_ORDER_CONFLICT(1108, "Scene action order must be unique within the scene", HttpStatus.CONFLICT),
    SCENE_ACTION_CONFIGURATION_INVALID(1109, "Scene action and value must be valid", HttpStatus.BAD_REQUEST),
    SCENE_DEVICE_HOME_MISMATCH(1110, "Scene action device must belong to the scene's home", HttpStatus.BAD_REQUEST),
    SCENE_ENABLED_REQUIRED(1111, "Scene enabled status is required", HttpStatus.BAD_REQUEST),
    SCENE_ACTION_INVALID(1112, "Scene action is not supported", HttpStatus.BAD_REQUEST),
    SCENE_ACTION_VALUE_INVALID(1113, "Scene action value is invalid for the selected action", HttpStatus.BAD_REQUEST),
    SCENE_ACTIONS_INVALID(1114, "Scene actions must use unique contiguous order values starting at zero", HttpStatus.BAD_REQUEST),
    SCENE_REORDER_INVALID(1115, "Reorder payload must contain every scene action exactly once", HttpStatus.BAD_REQUEST),
    INVALID_REQUEST(1116, "Request body is invalid", HttpStatus.BAD_REQUEST),
    SCENE_ICON_INVALID(1117, "Scene icon must not exceed 50 characters", HttpStatus.BAD_REQUEST),
    SCENE_DISABLED(1118, "Scene is disabled", HttpStatus.BAD_REQUEST),
    SCENE_SCHEDULE_INVALID(1119, "Scene schedule is invalid", HttpStatus.BAD_REQUEST),
    SCENE_SCHEDULE_NOT_FOUND(1131, "Scene schedule not found", HttpStatus.NOT_FOUND),
    SCENE_IN_USE(1132, "Scene is used by an automation rule", HttpStatus.CONFLICT),
    SCENE_ACTION_DUPLICATE(1133, "Kịch bản đã có hành động này cho cùng thiết bị", HttpStatus.CONFLICT),
    SCHEDULE_TIME_DUPLICATE(1134, "Trùng giờ với một lịch chạy khác vào cùng ngày", HttpStatus.CONFLICT),

    // Automation and behavior prototypes
    AUTOMATION_RULE_NOT_FOUND(1200, "Automation rule not found", HttpStatus.NOT_FOUND),
    AUTOMATION_NAME_INVALID(1201, "Automation rule name is invalid", HttpStatus.BAD_REQUEST),
    AUTOMATION_NAME_ALREADY_EXISTS(1202, "An automation rule with this name already exists", HttpStatus.CONFLICT),
    AUTOMATION_TRIGGER_INVALID(1203, "Automation trigger type is invalid", HttpStatus.BAD_REQUEST),
    AUTOMATION_ENABLED_REQUIRED(1204, "Automation enabled status is required", HttpStatus.BAD_REQUEST),
    AUTOMATION_CONDITION_INVALID(1205, "Automation condition is invalid", HttpStatus.BAD_REQUEST),
    AUTOMATION_ACTION_INVALID(1206, "Automation action is invalid", HttpStatus.BAD_REQUEST),
    AUTOMATION_DEVICE_HOME_MISMATCH(1207, "Automation device must belong to the rule home", HttpStatus.BAD_REQUEST),
    AUTOMATION_EVENT_INVALID(1208, "Automation event is invalid", HttpStatus.BAD_REQUEST),
    AUTOMATION_SCHEDULE_REQUIRED(1209, "Quy tắc hẹn giờ cần ít nhất một giờ chạy đang bật", HttpStatus.BAD_REQUEST),
    AUTOMATION_CONDITION_DUPLICATE(1210, "Quy tắc có hai điều kiện giống hệt nhau", HttpStatus.BAD_REQUEST),
    AUTOMATION_ACTION_CONFLICT(1211, "Quy tắc có hành động trùng hoặc mâu thuẫn trên cùng thiết bị mà không có bước chờ ở giữa", HttpStatus.BAD_REQUEST),
    AUTOMATION_ACTION_SELF_TRIGGER(1212, "Hành động bật/tắt chính thiết bị đang làm điều kiện của quy tắc", HttpStatus.BAD_REQUEST),
    BEHAVIOR_DATASET_INVALID(1300, "Behavior dataset request is invalid", HttpStatus.BAD_REQUEST),
    BEHAVIOR_DEVICE_REQUIRED(1301, "At least one device is required to generate behavior data", HttpStatus.BAD_REQUEST),
    RECOMMENDATION_NOT_FOUND(1302, "Recommendation not found", HttpStatus.NOT_FOUND),
    RECOMMENDATION_ALREADY_RESOLVED(1303, "Recommendation is already resolved", HttpStatus.CONFLICT),
    RECOMMENDATION_ENGINE_UNAVAILABLE(1304, "Dịch vụ gợi ý tạm thời không phản hồi, vui lòng thử lại sau", HttpStatus.BAD_GATEWAY),
    NOTIFICATION_NOT_FOUND(1400, "Notification not found", HttpStatus.NOT_FOUND),
    TWIN_LAYOUT_GEOMETRY_INVALID(1125, "Twin layout geometry must use finite normalized coordinates", HttpStatus.BAD_REQUEST),
    TWIN_LAYOUT_ROOM_INVALID(1126, "Twin layout references an invalid room", HttpStatus.BAD_REQUEST),
    TWIN_LAYOUT_DEVICE_INVALID(1127, "Twin layout references an invalid device", HttpStatus.BAD_REQUEST),
    TWIN_LAYOUT_SENSOR_INVALID(1128, "Twin layout references an invalid sensor stream", HttpStatus.BAD_REQUEST),
    TWIN_LAYOUT_DUPLICATE_ENTRY(1129, "Twin layout contains a duplicate entry", HttpStatus.BAD_REQUEST),
    TWIN_LAYOUT_REVISION_CONFLICT(1130, "Twin layout revision is out of date", HttpStatus.CONFLICT),

    // Các mã lỗi chung
    UNCATEGORIZED_EXCEPTION(9999, "Lỗi không xác định", HttpStatus.INTERNAL_SERVER_ERROR),
    INVALID_KEY(1001, "Lỗi hệ thống: Message key không hợp lệ", HttpStatus.BAD_REQUEST),
    
    // Các mã lỗi nghiệp vụ
    USER_EXISTED(1002, "Tài khoản đã tồn tại", HttpStatus.BAD_REQUEST),
    USER_NOT_FOUND(1003, "Không tìm thấy tài khoản", HttpStatus.NOT_FOUND),
    UNAUTHENTICATED(1004, "Chưa xác thực hoặc token không hợp lệ", HttpStatus.UNAUTHORIZED),
    UNAUTHORIZED(1005, "Bạn không có quyền truy cập chức năng này", HttpStatus.FORBIDDEN),

    // Các mã lỗi validation & auth bổ sung
    INVALID_CREDENTIALS(1006, "Email hoặc mật khẩu không chính xác", HttpStatus.BAD_REQUEST),
    ACCOUNT_LOCKED(1007, "Tài khoản tạm thời bị khóa do đăng nhập sai nhiều lần", HttpStatus.FORBIDDEN),
    ACCOUNT_DISABLED(1008, "Tài khoản đã bị vô hiệu hóa", HttpStatus.FORBIDDEN),
    GOOGLE_AUTH_FAILED(1013, "Xác thực Google OAuth thất bại", HttpStatus.UNAUTHORIZED),
    FULL_NAME_REQUIRED(1017, "Họ và tên không được để trống", HttpStatus.BAD_REQUEST),
    FULL_NAME_INVALID(1018, "Họ và tên quá dài (tối đa 150 ký tự)", HttpStatus.BAD_REQUEST),
    EMAIL_REQUIRED(1019, "Email không được để trống", HttpStatus.BAD_REQUEST),
    INVALID_EMAIL(1020, "Định dạng email không hợp lệ", HttpStatus.BAD_REQUEST),
    PASSWORD_REQUIRED(1021, "Mật khẩu không được để trống", HttpStatus.BAD_REQUEST),
    PASSWORD_TOO_SHORT(1022, "Mật khẩu phải có ít nhất 8 ký tự", HttpStatus.BAD_REQUEST),
    GOOGLE_TOKEN_REQUIRED(1023, "Google ID Token không được để trống", HttpStatus.BAD_REQUEST),
    AVATAR_FILE_REQUIRED(1026, "Vui lòng chọn ảnh đại diện", HttpStatus.BAD_REQUEST),
    AVATAR_FILE_TYPE_INVALID(1027, "Ảnh đại diện phải có định dạng JPEG, PNG, WebP hoặc GIF", HttpStatus.BAD_REQUEST),
    AVATAR_FILE_TOO_LARGE(1028, "Ảnh đại diện không được vượt quá 5 MB", HttpStatus.BAD_REQUEST),
    AVATAR_UPLOAD_FAILED(1029, "Không thể tải ảnh đại diện lên, vui lòng thử lại sau", HttpStatus.BAD_GATEWAY),

    // Các mã lỗi điều khiển thiết bị (Device & Command)

    INVALID_DEVICE_ACTION(1031, "Hành động điều khiển không hợp lệ", HttpStatus.BAD_REQUEST),
    INVALID_RGB_VALUE(1032, "Giá trị RGB không hợp lệ (phải từ 0 đến 255)", HttpStatus.BAD_REQUEST),
    INVALID_BRIGHTNESS_VALUE(1033, "Giá trị độ sáng không hợp lệ (phải từ 0 đến 100)", HttpStatus.BAD_REQUEST),
    DEVICE_MQTT_TOPIC_MISSING(1034, "Thiết bị chưa được cấu hình MQTT topic", HttpStatus.BAD_REQUEST),
    MQTT_PUBLISH_FAILED(1035, "Không thể gửi lệnh điều khiển tới thiết bị qua MQTT broker", HttpStatus.INTERNAL_SERVER_ERROR),
    AC_TEMPERATURE_INVALID(1036, "Nhiệt độ điều hòa phải nằm trong khoảng từ 20 đến 30 độ C", HttpStatus.BAD_REQUEST),
    AC_MODE_INVALID(1037, "Chế độ điều hòa không hợp lệ. Các chế độ hợp lệ: AUTO, COOL, DRY, HEAT", HttpStatus.BAD_REQUEST),
    AC_FAN_INVALID(1038, "Tốc độ quạt không hợp lệ. Các mức hợp lệ: AUTO, LOW, MID, HIGH", HttpStatus.BAD_REQUEST),
    AC_TIMER_INVALID(1039, "Thời gian hẹn giờ không hợp lệ (giờ từ 0 đến 24)", HttpStatus.BAD_REQUEST),
    GATE_ACTION_INVALID(1040, "Hành động điều khiển cổng không hợp lệ. Các hành động hợp lệ: OPEN, CLOSE, STOP", HttpStatus.BAD_REQUEST),
    DEVICE_OFFLINE(1048, "Thiết bị đang ngoại tuyến hoặc chưa kết nối", HttpStatus.CONFLICT),
    // Notification Core
    NOTIFICATION_EVENT_INVALID(1025, "Dữ liệu thông báo không hợp lệ", HttpStatus.BAD_REQUEST),

    // Device Onboarding & QR
    DEVICE_SERIAL_EXISTS(1041, "Số serial thiết bị đã tồn tại", HttpStatus.CONFLICT),
    QR_TOKEN_INVALID(1042, "Mã QR không hợp lệ", HttpStatus.BAD_REQUEST),
    QR_TOKEN_EXPIRED(1043, "Mã QR đã hết hạn", HttpStatus.BAD_REQUEST),
    QR_TOKEN_USED(1044, "Mã QR đã được sử dụng", HttpStatus.BAD_REQUEST),
    DEVICE_ALREADY_CLAIMED(1045, "Thiết bị này đã được thêm vào hệ thống", HttpStatus.CONFLICT),
    ROOM_NOT_FOUND(1046, "Phòng không tồn tại hoặc không thuộc ngôi nhà", HttpStatus.NOT_FOUND),
    ROOM_ACCESS_DENIED(1047, "Bạn không có quyền thêm thiết bị vào phòng này", HttpStatus.FORBIDDEN),
    ROOM_NAME_INVALID(1051, "Tên phòng không được để trống", HttpStatus.BAD_REQUEST),
    ROOM_NAME_ALREADY_EXISTS(1052, "Tên phòng đã tồn tại trong ngôi nhà", HttpStatus.CONFLICT),
    SERIAL_NUMBER_REQUIRED(1049, "Số serial không được để trống", HttpStatus.BAD_REQUEST),
    DEVICE_NAME_REQUIRED(1049, "Tên thiết bị không được để trống", HttpStatus.BAD_REQUEST),
    DEVICE_TYPE_REQUIRED(1050, "Loại thiết bị không được để trống", HttpStatus.BAD_REQUEST),
    OTA_PACKAGE_NOT_FOUND(1600, "Firmware package not found", HttpStatus.NOT_FOUND),
    OTA_CAMPAIGN_CONFLICT(1601, "Active OTA campaign already exists for this device type", HttpStatus.CONFLICT),
    OTA_CAMPAIGN_NOT_FOUND(1602, "OTA campaign not found", HttpStatus.NOT_FOUND),
    OTA_PACKAGE_INVALID(1603, "Gói firmware OTA không hợp lệ hoặc thiếu dữ liệu bắt buộc", HttpStatus.BAD_REQUEST),
    OTA_FILE_TOO_LARGE(1604, "Tệp firmware OTA không được vượt quá 20 MB", HttpStatus.PAYLOAD_TOO_LARGE),
    OTA_NO_TARGET_NODES(1605, "Không tìm thấy Edge Node trực tuyến phù hợp với loại thiết bị của bản firmware", HttpStatus.BAD_REQUEST),
    OTA_FILE_STORAGE_FAILED(1606, "Không thể lưu trữ hoặc đọc tệp firmware trên máy chủ", HttpStatus.INTERNAL_SERVER_ERROR),
    GATEWAY_DISCONNECTED(1610, "MQTT Broker hiện đang mất kết nối, không thể gửi gói tin xuống Node", HttpStatus.SERVICE_UNAVAILABLE),
    PING_TIMEOUT(1611, "Edge Node không phản hồi gói tin MQTT Ping trong thời gian quy định", HttpStatus.GATEWAY_TIMEOUT),
    GUARDIAN_RULE_NOT_FOUND(1500, "Parental guardian rule not found", HttpStatus.NOT_FOUND),
    GUARDIAN_RULE_INVALID(1501, "Parental guardian rule parameters are invalid", HttpStatus.BAD_REQUEST),

    // Home membership & ownership protection
    CANNOT_REMOVE_OWNER(1053, "Không thể xóa chủ nhà", HttpStatus.FORBIDDEN),
    CANNOT_CHANGE_OWNER_ROLE(1054, "Không thể thay đổi vai trò của chủ nhà", HttpStatus.FORBIDDEN),
    CANNOT_REMOVE_SELF(1055, "Bạn không thể tự xóa chính mình khỏi nhà", HttpStatus.BAD_REQUEST),
    LAST_OWNER_REQUIRED(1056, "Ngôi nhà phải có ít nhất một chủ nhà đang hoạt động", HttpStatus.BAD_REQUEST),
    MEMBER_NOT_FOUND(1057, "Không tìm thấy thành viên trong nhà", HttpStatus.NOT_FOUND),
    MEMBER_ACCESS_CONFLICT(1058, "Cấu hình phân quyền đã bị thay đổi bởi người khác", HttpStatus.CONFLICT),
    INVALID_ACCESS_PAYLOAD(1059, "Dữ liệu phân quyền không hợp lệ", HttpStatus.BAD_REQUEST),
    CANNOT_MODIFY_OWNER_ACCESS(1060, "Không thể thay đổi quyền của chủ nhà", HttpStatus.CONFLICT),
    STALE_ACCESS_VERSION(1061, "Phiên bản cấu hình phân quyền đã cũ. Vui lòng tải lại dữ liệu", HttpStatus.CONFLICT),
    FEATURE_DISABLED(1062, "Chưa bật quyền tùy chỉnh", HttpStatus.CONFLICT),
    MEMBER_ALREADY_EXISTS(1063, "Người dùng này đã là thành viên của ngôi nhà", HttpStatus.CONFLICT),
    INVITATION_ALREADY_EXISTS(1064, "Đã có lời mời đang chờ xử lý cho email này", HttpStatus.CONFLICT),
    CANNOT_LOCK_SELF(1065, "Bạn không thể tự khóa hoặc vô hiệu hóa tài khoản của chính mình", HttpStatus.BAD_REQUEST),

    // Anomaly detection & management
    ANOMALY_NOT_FOUND(1700, "Bất thường không tồn tại hoặc không thuộc ngôi nhà", HttpStatus.NOT_FOUND),
    ANOMALY_INVALID_STATUS(1701, "Trạng thái bất thường không hợp lệ cho thao tác này", HttpStatus.BAD_REQUEST),
    SECURITY_EVENT_NOT_FOUND(1710, "Sự kiện an ninh không tồn tại hoặc không thuộc ngôi nhà", HttpStatus.NOT_FOUND),
    SECURITY_EVENT_INVALID_STATUS(1711, "Trạng thái sự kiện an ninh không hợp lệ cho thao tác này", HttpStatus.BAD_REQUEST),

    // Maintenance tickets
    MAINTENANCE_TICKET_NOT_FOUND(1730, "Ticket bảo trì không tồn tại", HttpStatus.NOT_FOUND),
    MAINTENANCE_INVALID_REQUEST(1731, "Dữ liệu yêu cầu bảo trì không hợp lệ", HttpStatus.BAD_REQUEST),
    MAINTENANCE_INVALID_SLOT(1732, "Khung giờ không hợp lệ: phải trong 07:00-21:00, cách hiện tại ít nhất 2 giờ, trong 14 ngày tới, dài 30 phút-8 giờ và không chồng nhau", HttpStatus.BAD_REQUEST),
    MAINTENANCE_INVALID_STATUS(1733, "Trạng thái ticket không cho phép thao tác này", HttpStatus.CONFLICT),
    MAINTENANCE_DEVICE_HAS_ACTIVE_TICKET(1734, "Thiết bị đang có một ticket bảo trì chưa hoàn tất", HttpStatus.CONFLICT),
    MAINTENANCE_SCHEDULE_CONFLICT(1735, "Khung giờ này trùng với lịch kiểm tra khác", HttpStatus.CONFLICT),
    MAINTENANCE_ATTACHMENT_REQUIRED(1736, "Vui lòng chọn tệp ảnh để tải lên", HttpStatus.BAD_REQUEST),
    MAINTENANCE_ATTACHMENT_TYPE_INVALID(1737, "Chỉ hỗ trợ ảnh định dạng JPEG, PNG hoặc WebP hợp lệ", HttpStatus.BAD_REQUEST),
    MAINTENANCE_ATTACHMENT_TOO_LARGE(1738, "Mỗi ảnh đính kèm không được vượt quá 5 MB", HttpStatus.PAYLOAD_TOO_LARGE),

    // Installation contracts
    CONTRACT_NOT_FOUND(1750, "Hợp đồng lắp đặt không tồn tại", HttpStatus.NOT_FOUND),
    CONTRACT_INVALID_REQUEST(1751, "Dữ liệu hợp đồng lắp đặt không hợp lệ", HttpStatus.BAD_REQUEST),
    CONTRACT_INVALID_STATUS(1752, "Trạng thái hợp đồng không cho phép thực hiện thao tác này", HttpStatus.CONFLICT),
    CONTRACT_CLAIM_TOKEN_INVALID(1753, "Mã liên kết hợp đồng không hợp lệ hoặc đã hết hạn", HttpStatus.BAD_REQUEST),
    CONTRACT_ALREADY_CLAIMED(1754, "Hợp đồng này đã được gắn vào một tài khoản khác", HttpStatus.CONFLICT),
    CONTRACT_LOCKED_AFTER_SIGN(1755, "Hợp đồng đã được ký kết và khóa nội dung, không thể chỉnh sửa", HttpStatus.CONFLICT),
    CONTRACT_HANDOVER_FAILED(1756, "Không thể hoàn tất bàn giao hệ thống cho hợp đồng này", HttpStatus.BAD_REQUEST),
    CONTRACT_OWNER_ACCOUNT_MISSING(1757, "Khách hàng chưa có tài khoản HESTA. Hãy tạo tài khoản hoặc nhập email Google của khách để làm chủ nhà", HttpStatus.BAD_REQUEST),
    CONTRACT_OWNER_PASSWORD_INVALID(1758, "Mật khẩu tạm cho tài khoản khách phải có ít nhất 8 ký tự", HttpStatus.BAD_REQUEST),
    MAINTENANCE_ATTACHMENT_LIMIT_EXCEEDED(1739, "Mỗi ticket chỉ được đính kèm tối đa 5 ảnh", HttpStatus.BAD_REQUEST),
    MAINTENANCE_ATTACHMENT_NOT_FOUND(1740, "Ảnh đính kèm không tồn tại hoặc không thuộc quyền sở hữu của bạn", HttpStatus.BAD_REQUEST),
    MAINTENANCE_ATTACHMENT_UPLOAD_FAILED(1741, "Không thể tải ảnh đính kèm lên hệ thống, vui lòng thử lại sau", HttpStatus.BAD_GATEWAY),
    MAINTENANCE_CHAT_NOT_FOUND(1742, "Phiên hội thoại trợ lý không tồn tại", HttpStatus.NOT_FOUND),
    MAINTENANCE_CHAT_INVALID_STATE(1743, "Trạng thái phiên hội thoại không cho phép thao tác này", HttpStatus.CONFLICT),
    MAINTENANCE_RATE_LIMITED(1744, "Bạn đã vượt quá giới hạn lượt sử dụng trong ngày, vui lòng thử lại sau", HttpStatus.TOO_MANY_REQUESTS),
    AI_SERVICE_DISABLED(1745, "Tính năng AI hiện đang tắt trên hệ thống", HttpStatus.SERVICE_UNAVAILABLE),
    AI_SERVICE_UNAVAILABLE(1746, "Dịch vụ AI tạm thời không phản hồi, vui lòng thử lại sau", HttpStatus.BAD_GATEWAY),
    AI_SERVICE_RATE_LIMITED(1747, "Dịch vụ AI đang quá tải, vui lòng thử lại sau ít phút", HttpStatus.TOO_MANY_REQUESTS),
    AI_SERVICE_SAFETY_BLOCKED(1748, "Nội dung bị bộ lọc an toàn của dịch vụ AI từ chối", HttpStatus.UNPROCESSABLE_ENTITY),

    // Gesture AI shortcuts
    GESTURE_SHORTCUT_INVALID(1800, "Phím tắt cử chỉ không hợp lệ", HttpStatus.BAD_REQUEST),

    // Biometric access (fingerprint + Face AI)
    BIOMETRIC_DOOR_INVALID(1900, "Thiết bị không phải cửa thuộc ngôi nhà này", HttpStatus.BAD_REQUEST),
    BIOMETRIC_MEMBER_INVALID(1901, "Người dùng không phải thành viên của ngôi nhà", HttpStatus.BAD_REQUEST),
    FINGERPRINT_NOT_FOUND(1902, "Không tìm thấy vân tay", HttpStatus.NOT_FOUND),
    FINGERPRINT_ENROLL_BUSY(1903, "Cảm biến đang đăng ký một vân tay khác, vui lòng chờ hoặc hủy phiên trước", HttpStatus.CONFLICT),
    FINGERPRINT_SLOTS_FULL(1904, "Bộ nhớ vân tay của cảm biến đã đầy", HttpStatus.CONFLICT),
    FINGERPRINT_NOT_ENROLLING(1905, "Vân tay không ở trạng thái đang đăng ký", HttpStatus.CONFLICT),
    FACE_PROFILE_NOT_FOUND(1910, "Không tìm thấy hồ sơ khuôn mặt", HttpStatus.NOT_FOUND),
    FACE_SAMPLE_INVALID(1911, "Video khuôn mặt không hợp lệ (chỉ nhận video, tối đa 20MB)", HttpStatus.BAD_REQUEST),
    FACE_SAMPLE_MISSING(1912, "Hồ sơ khuôn mặt chưa có video mẫu", HttpStatus.NOT_FOUND),
    FACE_SAMPLE_STORAGE_FAILED(1913, "Không lưu được video khuôn mặt", HttpStatus.INTERNAL_SERVER_ERROR),
    BIOMETRIC_NAME_REQUIRED(1914, "Vui lòng nhập tên người", HttpStatus.BAD_REQUEST);


    private final int code;
    private final String message;
    private final HttpStatus statusCode; // Trạng thái HTTP tương ứng

    ErrorCode(int code, String message, HttpStatus statusCode) {
        this.code = code;
        this.message = message;
        this.statusCode = statusCode;
    }
}
