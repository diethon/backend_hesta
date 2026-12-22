package com.hesta.backend.falldetection;

import com.hesta.backend.entity.HomeMember;
import com.hesta.backend.enums.MemberStatus;
import com.hesta.backend.exception.AppException;
import com.hesta.backend.exception.ErrorCode;
import com.hesta.backend.falldetection.controller.FallCameraAccessController;
import com.hesta.backend.repository.HomeMemberRepository;
import com.hesta.backend.security.CustomUserDetails;
import com.hesta.backend.service.impl.RealtimeSubscriptionServiceImpl;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpStatus;

import java.util.Optional;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

class FallCameraAccessControllerTest {

    private final UUID cameraHome = UUID.randomUUID();
    private final UUID userId = UUID.randomUUID();
    private final CustomUserDetails user = mock(CustomUserDetails.class);
    private final HomeMemberRepository memberships = mock(HomeMemberRepository.class);
    private final RealtimeSubscriptionServiceImpl homeAccess = new RealtimeSubscriptionServiceImpl(memberships);
    private final FallCameraAccessController controller = new FallCameraAccessController(homeAccess, cameraHome);

    @Test
    void permitsActiveMembersAndDeniesAfterMembershipIsRemoved() {
        HomeMember member = HomeMember.builder().status(MemberStatus.ACTIVE).build();
        when(user.getId()).thenReturn(userId);
        when(memberships.findByHomeIdAndUserId(cameraHome, userId))
                .thenReturn(Optional.of(member), Optional.empty());

        assertEquals(HttpStatus.NO_CONTENT, controller.authorize(user, cameraHome).getStatusCode());
        assertEquals(ErrorCode.UNAUTHORIZED,
                assertThrows(AppException.class, () -> controller.authorize(user, cameraHome)).getErrorCode());
    }

    @Test
    void deniesOtherHomesAndMissingConfigurationBeforeCheckingMembership() {
        assertEquals(ErrorCode.UNAUTHORIZED,
                assertThrows(AppException.class, () -> controller.authorize(user, UUID.randomUUID())).getErrorCode());
        FallCameraAccessController disabled = new FallCameraAccessController(homeAccess, null);
        assertEquals(ErrorCode.UNAUTHORIZED,
                assertThrows(AppException.class, () -> disabled.authorize(user, cameraHome)).getErrorCode());
        verifyNoInteractions(memberships);
    }

    @Test
    void requiresAnAuthenticatedUser() {
        assertEquals(ErrorCode.UNAUTHENTICATED,
                assertThrows(AppException.class, () -> controller.authorize(null, cameraHome)).getErrorCode());
        verifyNoInteractions(memberships);
    }
}
