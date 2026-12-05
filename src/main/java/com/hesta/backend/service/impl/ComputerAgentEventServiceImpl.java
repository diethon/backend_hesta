package com.hesta.backend.service.impl;

import com.hesta.backend.dto.command.NotificationEvent;
import com.hesta.backend.entity.Device;
import com.hesta.backend.entity.Home;
import com.hesta.backend.entity.HomeMember;
import com.hesta.backend.enums.AccessLevel;
import com.hesta.backend.enums.AccessScope;
import com.hesta.backend.enums.HomeRole;
import com.hesta.backend.enums.MemberStatus;
import com.hesta.backend.enums.NotificationPriority;
import com.hesta.backend.enums.NotificationType;
import com.hesta.backend.repository.DeviceRepository;
import com.hesta.backend.repository.HomeMemberRepository;
import com.hesta.backend.service.ComputerAgentEventService;
import com.hesta.backend.service.HomeAuthorizationService;
import com.hesta.backend.service.NotificationService;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.util.Map;
import java.util.UUID;

/**
 * Chuyển sự kiện của agent máy tính thành thông báo. Nội dung thông báo do backend soạn (lấy tên thiết bị
 * từ CSDL), agent chỉ gửi loại sự kiện và số liệu. App nhận qua WebSocket ({@code NOTIFICATION_CREATED})
 * và hiện lên thanh thông báo của điện thoại / tablet.
 */
@Service
@RequiredArgsConstructor
@Slf4j
public class ComputerAgentEventServiceImpl implements ComputerAgentEventService {

    static final String COMPUTER_TYPE = "COMPUTER";

    private final DeviceRepository deviceRepository;
    private final HomeMemberRepository homeMemberRepository;
    private final HomeAuthorizationService homeAuthorizationService;
    private final NotificationService notificationService;

    @Override
    @Transactional
    public void handleAgentEvent(UUID deviceId, Map<String, Object> event) {
        String type = text(event.get("type"));
        Device device = deviceRepository.findByIdWithNode(deviceId).orElse(null);
        if (device == null) {
            log.warn("PC agent event {} for unknown device {}", type, deviceId);
            return;
        }
        if (!COMPUTER_TYPE.equalsIgnoreCase(device.getDeviceType())) {
            log.warn("Ignoring PC agent event {} from device {} of type {}", type, deviceId, device.getDeviceType());
            return;
        }
        Home home = device.getHome();
        if (home == null || home.getId() == null) {
            log.warn("PC agent event {}: device {} is not in a home", type, deviceId);
            return;
        }

        String deviceName = device.getName() != null && !device.getName().isBlank() ? device.getName().trim() : "Máy tính";
        Message message = compose(type, deviceName, event);
        if (message == null) {
            log.debug("Ignoring PC agent event type {} from device {}", type, deviceId);
            return;
        }
        notifyMembers(home.getId(), device.getId(), message);
    }

    record Message(String title, String body, NotificationPriority priority) {
    }

    static Message compose(String type, String deviceName, Map<String, Object> event) {
        String user = text(event.get("user"));
        String time = text(event.get("time"));
        Integer used = number(event.get("usedMinutes"));
        Integer remaining = number(event.get("remainingMinutes"));
        Integer allowed = number(event.get("allowedMinutes"));
        String curfew = text(event.get("curfew"));

        return switch (type.toUpperCase()) {
            case PC_ON -> new Message(
                    "Máy tính đã được bật",
                    deviceName + ": " + (user.isEmpty() ? "có người" : "tài khoản \"" + user + "\"") + " vừa đăng nhập"
                            + (time.isEmpty() ? "" : " lúc " + time)
                            + (used == null ? "." : ". Hôm nay đã dùng " + used + " phút."),
                    NotificationPriority.MEDIUM);
            case LIMIT_WARNING -> new Message(
                    "Sắp hết giờ dùng máy tính",
                    deviceName + ": còn khoảng " + (remaining == null ? "vài" : remaining) + " phút"
                            + (allowed == null ? "" : " trong " + allowed + " phút được phép") + " hôm nay.",
                    NotificationPriority.MEDIUM);
            case DAILY_LIMIT -> new Message(
                    "Đã tự tắt máy tính",
                    deviceName + ": đã dùng hết " + (allowed == null ? "số" : allowed) + " phút được phép hôm nay, máy đang được tắt.",
                    NotificationPriority.MEDIUM);
            case CURFEW -> new Message(
                    "Đến giờ nghỉ, tự tắt máy tính",
                    deviceName + ": đến giờ nghỉ" + (curfew.isEmpty() ? "" : " " + curfew) + ", máy đang được tắt.",
                    NotificationPriority.MEDIUM);
            case UNINSTALL -> new Message(
                    "Đã gỡ phần mềm giám sát máy tính",
                    deviceName + ": HestaSmartHomePcService đang được gỡ khỏi máy, máy sẽ không còn được giám sát.",
                    NotificationPriority.MEDIUM);
            default -> null;
        };
    }

    private void notifyMembers(UUID homeId, UUID deviceId, Message message) {
        for (HomeMember member : homeMemberRepository.findByHomeIdWithUser(homeId)) {
            if (member.getStatus() != MemberStatus.ACTIVE || member.getUser() == null) {
                continue;
            }
            UUID memberId = member.getUser().getId();
            boolean canView = member.getRole() == HomeRole.OWNER
                    || member.getAccessScope() == AccessScope.ALL
                    || homeAuthorizationService.hasDeviceAccess(memberId, deviceId, AccessLevel.VIEW);
            if (!canView) {
                continue;
            }
            try {
                notificationService.create(new NotificationEvent(
                        memberId, homeId, NotificationType.DEVICE, message.title(), message.body(), message.priority()));
            } catch (Exception ex) {
                // Một người nhận lỗi không được chặn những người còn lại.
                log.warn("Failed to notify member {} about computer {}: {}", memberId, deviceId, ex.getMessage());
            }
        }
    }

    private static String text(Object value) {
        return value == null ? "" : value.toString().trim();
    }

    private static Integer number(Object value) {
        if (value instanceof Number n) {
            return n.intValue();
        }
        try {
            return value == null ? null : (int) Math.round(Double.parseDouble(value.toString().trim()));
        } catch (NumberFormatException ex) {
            return null;
        }
    }
}
