package com.hesta.backend.realtime;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.hesta.backend.config.SecurityConfig;
import com.hesta.backend.entity.EdgeNode;
import com.hesta.backend.entity.Home;
import com.hesta.backend.entity.HomeMember;
import com.hesta.backend.entity.User;
import com.hesta.backend.enums.AccountStatus;
import com.hesta.backend.falldetection.dto.FallIncidentEventDTO;
import com.hesta.backend.falldetection.service.FallIncidentServiceImpl;
import com.hesta.backend.realtime.config.RealtimeConfig;
import com.hesta.backend.realtime.config.RealtimeWebSocketConfig;
import com.hesta.backend.realtime.model.RealtimeEvent;
import com.hesta.backend.realtime.model.RealtimeEventType;
import com.hesta.backend.realtime.publisher.RealtimeEventPublisher;
import com.hesta.backend.realtime.publisher.RealtimeEventPublisherImpl;
import com.hesta.backend.realtime.security.RealtimeWebSocketChannelInterceptor;
import com.hesta.backend.realtime.transport.RealtimeDestinations;
import com.hesta.backend.realtime.transport.WebSocketRealtimeTransport;
import com.hesta.backend.realtime.transport.WebSocketSessionManager;
import com.hesta.backend.repository.EdgeNodeRepository;
import com.hesta.backend.repository.HomeMemberRepository;
import com.hesta.backend.security.CustomUserDetails;
import com.hesta.backend.security.CustomUserDetailsService;
import com.hesta.backend.security.CustomAccessDeniedHandler;
import com.hesta.backend.security.CustomAuthenticationEntryPoint;
import com.hesta.backend.security.InternalApiKeyFilter;
import com.hesta.backend.security.JwtAuthenticationFilter;
import com.hesta.backend.security.JwtTokenProvider;
import com.hesta.backend.service.RealtimeSubscriptionService;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.boot.SpringBootConfiguration;
import org.springframework.boot.autoconfigure.EnableAutoConfiguration;
import org.springframework.boot.autoconfigure.jdbc.DataSourceAutoConfiguration;
import org.springframework.boot.autoconfigure.jdbc.DataSourceTransactionManagerAutoConfiguration;
import org.springframework.boot.autoconfigure.orm.jpa.HibernateJpaAutoConfiguration;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.web.server.LocalServerPort;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.context.annotation.Import;
import org.springframework.http.HttpHeaders;
import org.springframework.messaging.simp.stomp.StompFrameHandler;
import org.springframework.messaging.simp.stomp.StompHeaders;
import org.springframework.messaging.simp.stomp.StompSession;
import org.springframework.messaging.simp.stomp.StompSessionHandlerAdapter;
import org.springframework.messaging.simp.user.SimpUserRegistry;
import org.springframework.scheduling.concurrent.ThreadPoolTaskScheduler;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.web.socket.WebSocketHttpHeaders;
import org.springframework.web.socket.client.standard.StandardWebSocketClient;
import org.springframework.web.socket.messaging.WebSocketStompClient;

import java.lang.reflect.Type;
import java.util.List;
import java.util.Optional;
import java.util.UUID;
import java.util.concurrent.BlockingQueue;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

@SpringBootTest(
        classes = RealtimeWebSocketIntegrationTest.TestApplication.class,
        webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT,
        properties = "app.realtime.websocket.heartbeat=1s"
)
@ActiveProfiles("test")
class RealtimeWebSocketIntegrationTest {

    private static final String ACCESS_TOKEN = "integration-access-token";

    @LocalServerPort
    private int port;

    @MockitoBean
    private JwtTokenProvider jwtTokenProvider;

    @MockitoBean
    private CustomUserDetailsService userDetailsService;

    @MockitoBean
    private RealtimeSubscriptionService subscriptionService;

    @MockitoBean
    private HomeMemberRepository homeMemberRepository;

    @MockitoBean
    private EdgeNodeRepository edgeNodeRepository;

    @MockitoBean
    private com.hesta.backend.service.HomeAuthorizationService homeAuthorizationService;

    @Autowired
    private RealtimeEventPublisher realtimeEventPublisher;

    @Autowired
    private ObjectMapper objectMapper;

    @Autowired
    private FallIncidentServiceImpl fallIncidentService;

    @Autowired
    private SimpUserRegistry simpUserRegistry;

    private WebSocketStompClient stompClient;
    private ThreadPoolTaskScheduler clientTaskScheduler;
    private StompSession stompSession;

    @BeforeEach
    void setUp() {
        clientTaskScheduler = new ThreadPoolTaskScheduler();
        clientTaskScheduler.setPoolSize(1);
        clientTaskScheduler.setThreadNamePrefix("realtime-test-client-");
        clientTaskScheduler.initialize();
        stompClient = new WebSocketStompClient(new StandardWebSocketClient());
        stompClient.setTaskScheduler(clientTaskScheduler);
    }

    @AfterEach
    void tearDown() {
        if (stompSession != null && stompSession.isConnected()) {
            stompSession.disconnect();
        }
        stompClient.stop();
        clientTaskScheduler.shutdown();
    }

    @Test
    void publish_whenAuthenticatedClientSubscribesToHome_deliversOnlyMatchingHomeEvent() throws Exception {
        UUID userId = UUID.randomUUID();
        UUID subscribedHomeId = UUID.randomUUID();
        UUID otherHomeId = UUID.randomUUID();
        CustomUserDetails userDetails = principal(userId);
        when(jwtTokenProvider.validateToken(ACCESS_TOKEN)).thenReturn(true);
        when(jwtTokenProvider.getUserIdFromToken(ACCESS_TOKEN)).thenReturn(userId);
        when(userDetailsService.loadUserById(userId)).thenReturn(userDetails);
        CountDownLatch subscriptionAuthorized = new CountDownLatch(1);
        doAnswer(invocation -> {
            subscriptionAuthorized.countDown();
            return null;
        }).when(subscriptionService).authorizeSubscription(userId, subscribedHomeId, RealtimeDestinations.homeEvents(subscribedHomeId));

        stompSession = connect(ACCESS_TOKEN);
        BlockingQueue<JsonNode> receivedEvents = new LinkedBlockingQueue<>();
        stompSession.subscribe(
                RealtimeDestinations.homeEvents(subscribedHomeId),
                jsonFrameHandler(receivedEvents)
        );
        assertThat(subscriptionAuthorized.await(5, TimeUnit.SECONDS)).isTrue();

        realtimeEventPublisher.publish(RealtimeEvent.create(
                RealtimeEventType.DEVICE_STATE_CHANGED,
                otherHomeId,
                new TestPayload("other-home")
        ));
        assertThat(receivedEvents.poll(500, TimeUnit.MILLISECONDS)).isNull();

        RealtimeEvent<TestPayload> expected = RealtimeEvent.create(
                RealtimeEventType.DEVICE_STATE_CHANGED,
                subscribedHomeId,
                new TestPayload("subscribed-home")
        );
        realtimeEventPublisher.publish(expected);

        JsonNode received = receivedEvents.poll(5, TimeUnit.SECONDS);
        assertThat(received).isNotNull();
        assertThat(received.path("eventId").asText()).isEqualTo(expected.eventId());
        assertThat(received.path("type").asText()).isEqualTo("DEVICE_STATE_CHANGED");
        assertThat(received.path("homeId").asText()).isEqualTo(subscribedHomeId.toString());
        assertThat(received.path("data").path("value").asText()).isEqualTo("subscribed-home");
        verify(subscriptionService).authorizeSubscription(userId, subscribedHomeId, RealtimeDestinations.homeEvents(subscribedHomeId));
    }

    @Test
    void fallFromRegisteredCamera_deliversCountdownAndDismissalOnlyToItsHome() throws Exception {
        String cameraCode = "cam_livingroom_01";
        String destination = "/user" + FallIncidentServiceImpl.USER_FALL_DESTINATION;
        Home apartment109 = Home.builder().id(UUID.randomUUID()).name("Căn hộ 109").build();
        Home binhHome = Home.builder().id(UUID.randomUUID()).name("Nhà của Bình").build();
        User apartmentMember = User.builder().id(UUID.randomUUID()).email("apartment109@example.com").build();
        User binhMember = User.builder().id(UUID.randomUUID()).email("binh@example.com").build();
        when(edgeNodeRepository.findByNodeCodeWithHome(cameraCode))
                .thenReturn(Optional.of(EdgeNode.builder().nodeCode(cameraCode).home(apartment109).build()));
        when(homeMemberRepository.findByHomeIdWithUser(apartment109.getId()))
                .thenReturn(List.of(HomeMember.builder().home(apartment109).user(apartmentMember).build()));
        when(homeMemberRepository.findByHomeIdWithUser(binhHome.getId()))
                .thenReturn(List.of(HomeMember.builder().home(binhHome).user(binhMember).build()));
        authenticateFallMember("apartment109-token", apartmentMember);
        authenticateFallMember("binh-token", binhMember);

        stompSession = connect("apartment109-token");
        StompSession binhSession = connect("binh-token");
        BlockingQueue<JsonNode> apartmentEvents = new LinkedBlockingQueue<>();
        BlockingQueue<JsonNode> binhEvents = new LinkedBlockingQueue<>();
        try {
            stompSession.subscribe(destination, jsonFrameHandler(apartmentEvents));
            binhSession.subscribe(destination, jsonFrameHandler(binhEvents));
            for (int attempt = 0; attempt < 100 && fallSubscriptionCount(destination) != 2; attempt++) {
                Thread.sleep(20);
            }
            assertThat(fallSubscriptionCount(destination)).isEqualTo(2);

            var incident = fallIncidentService.processIncomingFallEvent(FallIncidentEventDTO.builder()
                    .deviceId(cameraCode)
                    .eventType("FALL_DETECTED")
                    .incidentClassification("ACCIDENTAL_FALL")
                    .build());
            try {
                JsonNode countdown = apartmentEvents.poll(5, TimeUnit.SECONDS);
                assertThat(countdown).as("fall event for Căn hộ 109").isNotNull();
                assertThat(countdown.path("id").asText()).isEqualTo(incident.getId().toString());
                assertThat(countdown.path("homeId").asText()).isEqualTo(apartment109.getId().toString());
                assertThat(countdown.path("state").asText()).isEqualTo("SUSPECTED_COUNTDOWN");
                assertThat(countdown.path("countdownRemainingSec").asInt()).isEqualTo(30);
            } finally {
                fallIncidentService.dismissIncident(incident.getId(), "Tôi ổn");
            }
            JsonNode dismissal = apartmentEvents.poll(5, TimeUnit.SECONDS);
            assertThat(dismissal).isNotNull();
            assertThat(dismissal.path("id").asText()).isEqualTo(incident.getId().toString());
            assertThat(dismissal.path("state").asText()).isEqualTo("FALSE_ALARM");
            assertThat(binhEvents.poll(500, TimeUnit.MILLISECONDS)).isNull();
        } finally {
            if (binhSession.isConnected()) {
                binhSession.disconnect();
            }
        }
    }

    @Test
    void connect_withoutStompBearerToken_rejectsAnonymousConnection() {
        assertThatThrownBy(() -> connect(null))
                .isInstanceOf(ExecutionException.class);
    }

    private StompSession connect(String accessToken) throws Exception {
        WebSocketHttpHeaders handshakeHeaders = new WebSocketHttpHeaders();
        handshakeHeaders.setOrigin("http://localhost:5173");
        StompHeaders connectHeaders = new StompHeaders();
        if (accessToken != null) {
            connectHeaders.set(HttpHeaders.AUTHORIZATION, "Bearer " + accessToken);
        }

        return stompClient.connectAsync(
                "ws://localhost:" + port + RealtimeDestinations.WEBSOCKET_ENDPOINT,
                handshakeHeaders,
                connectHeaders,
                new StompSessionHandlerAdapter() {
                }
        ).get(5, TimeUnit.SECONDS);
    }

    private StompFrameHandler jsonFrameHandler(BlockingQueue<JsonNode> receivedEvents) {
        return new StompFrameHandler() {
            @Override
            public Type getPayloadType(StompHeaders headers) {
                return byte[].class;
            }

            @Override
            public void handleFrame(StompHeaders headers, Object payload) {
                try {
                    receivedEvents.add(objectMapper.readTree((byte[]) payload));
                } catch (Exception exception) {
                    throw new IllegalStateException("Unable to read realtime test event", exception);
                }
            }
        };
    }

    private CustomUserDetails principal(UUID userId) {
        return principal(userId, "member@example.com");
    }

    private CustomUserDetails principal(UUID userId, String email) {
        return new CustomUserDetails(
                userId,
                email,
                "",
                AccountStatus.ACTIVE,
                List.of(() -> "ROLE_USER")
        );
    }

    private void authenticateFallMember(String token, User user) {
        when(jwtTokenProvider.validateToken(token)).thenReturn(true);
        when(jwtTokenProvider.getUserIdFromToken(token)).thenReturn(user.getId());
        when(userDetailsService.loadUserById(user.getId())).thenReturn(principal(user.getId(), user.getEmail()));
    }

    private int fallSubscriptionCount(String destination) {
        return simpUserRegistry.findSubscriptions(subscription -> destination.equals(subscription.getDestination())).size();
    }

    private record TestPayload(String value) {
    }

    @SpringBootConfiguration
    @EnableAutoConfiguration(exclude = {
            DataSourceAutoConfiguration.class,
            DataSourceTransactionManagerAutoConfiguration.class,
            HibernateJpaAutoConfiguration.class
    })
    @Import({
            RealtimeConfig.class,
            RealtimeWebSocketConfig.class,
            RealtimeWebSocketChannelInterceptor.class,
            WebSocketRealtimeTransport.class,
            WebSocketSessionManager.class,
            RealtimeEventPublisherImpl.class,
            FallIncidentServiceImpl.class,
            SecurityConfig.class,
            InternalApiKeyFilter.class,
            JwtAuthenticationFilter.class,
            CustomAuthenticationEntryPoint.class,
            CustomAccessDeniedHandler.class
    })
    static class TestApplication {
    }
}
