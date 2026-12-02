package com.hesta.backend.service;

import com.hesta.backend.dto.command.NotificationEvent;
import com.hesta.backend.entity.Device;
import com.hesta.backend.entity.Home;
import com.hesta.backend.entity.HomeMember;
import com.hesta.backend.entity.Room;
import com.hesta.backend.entity.User;
import com.hesta.backend.enums.AccessLevel;
import com.hesta.backend.enums.AccessScope;
import com.hesta.backend.enums.HomeRole;
import com.hesta.backend.enums.MemberStatus;
import com.hesta.backend.enums.NotificationType;
import com.hesta.backend.repository.DeviceRepository;
import com.hesta.backend.repository.HomeMemberRepository;
import com.hesta.backend.service.impl.ComputerAgentEventServiceImpl;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.ArgumentCaptor;
import org.mockito.InjectMocks;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;

import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

@ExtendWith(MockitoExtension.class)
class ComputerAgentEventServiceImplTest {

    @Mock
    private DeviceRepository deviceRepository;
    @Mock
    private HomeMemberRepository homeMemberRepository;
    @Mock
    private HomeAuthorizationService homeAuthorizationService;
    @Mock
    private NotificationService notificationService;

    @InjectMocks
    private ComputerAgentEventServiceImpl service;

    private Home home;
    private Device computer;
    private User owner;

    @BeforeEach
    void setUp() {
        owner = User.builder().id(UUID.randomUUID()).email("owner@example.com").fullName("Owner").build();
        home = Home.builder().id(UUID.randomUUID()).name("Home").createdBy(owner).build();
        Room room = Room.builder().id(UUID.randomUUID()).name("Phòng ngủ").home(home).build();
        computer = Device.builder().id(UUID.randomUUID()).name("Máy tính của Bin").deviceType("COMPUTER")
                .room(room).build();
    }

    @Test
    void pcOn_notifiesOwnerWithDeviceNameUserAndUsage() {
        when(deviceRepository.findByIdWithNode(computer.getId())).thenReturn(Optional.of(computer));
        when(homeMemberRepository.findByHomeIdWithUser(home.getId())).thenReturn(List.of(member(owner, HomeRole.OWNER, null)));

        service.handleAgentEvent(computer.getId(), Map.of(
                "source", "PC_AGENT", "type", "PC_ON", "user", "Bin", "time", "19:05", "usedMinutes", 35));

        ArgumentCaptor<NotificationEvent> sent = ArgumentCaptor.forClass(NotificationEvent.class);
        verify(notificationService).create(sent.capture());
        NotificationEvent n = sent.getValue();
        assertThat(n.userId()).isEqualTo(owner.getId());
        assertThat(n.homeId()).isEqualTo(home.getId());
        assertThat(n.type()).isEqualTo(NotificationType.DEVICE);
        assertThat(n.title()).isEqualTo("Máy tính đã được bật");
        assertThat(n.message()).isEqualTo("Máy tính của Bin: tài khoản \"Bin\" vừa đăng nhập lúc 19:05. Hôm nay đã dùng 35 phút.");
    }

    @Test
    void limitWarning_skipsMembersWithoutAccessAndInactiveMembers() {
        User viewer = User.builder().id(UUID.randomUUID()).email("v@example.com").fullName("Viewer").build();
        User stranger = User.builder().id(UUID.randomUUID()).email("s@example.com").fullName("Stranger").build();
        User left = User.builder().id(UUID.randomUUID()).email("l@example.com").fullName("Left").build();
        HomeMember inactive = member(left, HomeRole.MEMBER, AccessScope.ALL);
        inactive.setStatus(MemberStatus.DISABLED);
        when(deviceRepository.findByIdWithNode(computer.getId())).thenReturn(Optional.of(computer));
        when(homeMemberRepository.findByHomeIdWithUser(home.getId())).thenReturn(List.of(
                member(viewer, HomeRole.MEMBER, null), member(stranger, HomeRole.MEMBER, null), inactive));
        when(homeAuthorizationService.hasDeviceAccess(viewer.getId(), computer.getId(), AccessLevel.VIEW)).thenReturn(true);
        when(homeAuthorizationService.hasDeviceAccess(stranger.getId(), computer.getId(), AccessLevel.VIEW)).thenReturn(false);

        service.handleAgentEvent(computer.getId(), Map.of(
                "source", "PC_AGENT", "type", "LIMIT_WARNING", "remainingMinutes", 5, "allowedMinutes", 120));

        ArgumentCaptor<NotificationEvent> sent = ArgumentCaptor.forClass(NotificationEvent.class);
        verify(notificationService, times(1)).create(sent.capture());
        assertThat(sent.getValue().userId()).isEqualTo(viewer.getId());
        assertThat(sent.getValue().message()).isEqualTo("Máy tính của Bin: còn khoảng 5 phút trong 120 phút được phép hôm nay.");
    }

    @Test
    void eventFromNonComputerDevice_isIgnored() {
        Device lamp = Device.builder().id(UUID.randomUUID()).name("Đèn").deviceType("LIGHT").build();
        when(deviceRepository.findByIdWithNode(lamp.getId())).thenReturn(Optional.of(lamp));

        service.handleAgentEvent(lamp.getId(), Map.of("source", "PC_AGENT", "type", "PC_ON"));

        verify(notificationService, never()).create(any());
    }

    @Test
    void unknownEventType_isIgnored() {
        when(deviceRepository.findByIdWithNode(computer.getId())).thenReturn(Optional.of(computer));

        service.handleAgentEvent(computer.getId(), Map.of("source", "PC_AGENT", "type", "SOMETHING_ELSE"));

        verify(notificationService, never()).create(any());
    }

    @Test
    void curfewMessage_includesWindow() {
        when(deviceRepository.findByIdWithNode(computer.getId())).thenReturn(Optional.of(computer));
        when(homeMemberRepository.findByHomeIdWithUser(home.getId())).thenReturn(List.of(member(owner, HomeRole.OWNER, null)));

        service.handleAgentEvent(computer.getId(), Map.of("source", "PC_AGENT", "type", "CURFEW", "curfew", "21:30-06:00"));

        ArgumentCaptor<NotificationEvent> sent = ArgumentCaptor.forClass(NotificationEvent.class);
        verify(notificationService).create(sent.capture());
        assertThat(sent.getValue().message()).isEqualTo("Máy tính của Bin: đến giờ nghỉ 21:30-06:00, máy đang được tắt.");
    }

    private HomeMember member(User user, HomeRole role, AccessScope scope) {
        return HomeMember.builder().home(home).user(user).role(role).accessScope(scope).status(MemberStatus.ACTIVE).build();
    }
}
