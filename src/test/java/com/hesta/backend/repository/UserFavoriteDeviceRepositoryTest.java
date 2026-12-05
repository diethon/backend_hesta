package com.hesta.backend.repository;

import com.hesta.backend.entity.Device;
import com.hesta.backend.entity.Home;
import com.hesta.backend.entity.Room;
import com.hesta.backend.entity.User;
import com.hesta.backend.enums.AuthProvider;
import com.hesta.backend.enums.DeviceStatus;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.jdbc.AutoConfigureTestDatabase;
import org.springframework.boot.test.autoconfigure.orm.jpa.DataJpaTest;
import org.springframework.test.context.TestPropertySource;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.support.TransactionTemplate;

import java.util.Map;
import java.util.UUID;
import java.util.concurrent.Callable;
import java.util.concurrent.CyclicBarrier;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

import static org.assertj.core.api.Assertions.assertThat;

@DataJpaTest
@AutoConfigureTestDatabase(replace = AutoConfigureTestDatabase.Replace.NONE)
@TestPropertySource(properties = "spring.datasource.url=jdbc:h2:mem:hesta-favorite-test;MODE=PostgreSQL;DATABASE_TO_LOWER=TRUE")
@Transactional(propagation = Propagation.NOT_SUPPORTED)
class UserFavoriteDeviceRepositoryTest {

    @Autowired private UserFavoriteDeviceRepository favorites;
    @Autowired private UserRepository users;
    @Autowired private HomeRepository homes;
    @Autowired private RoomRepository rooms;
    @Autowired private DeviceRepository devices;
    @Autowired private PlatformTransactionManager transactionManager;

    @Test
    void concurrentPinsOfSameDeviceBothSucceedAndCreateOneFavorite() throws Exception {
        TransactionTemplate transaction = new TransactionTemplate(transactionManager);
        User owner = users.save(User.builder()
                .fullName("Favorite Test Owner")
                .email("favorite-test-owner@example.com")
                .provider(AuthProvider.LOCAL)
                .build());
        Home home = homes.save(Home.builder().name("Favorite test home").createdBy(owner).build());
        Room room = rooms.save(Room.builder().name("Living room").home(home).build());
        Device device = devices.save(Device.builder().name("Lamp").deviceType("LIGHT")
                .room(room).status(DeviceStatus.ONLINE).currentState(Map.of()).build());

        CyclicBarrier start = new CyclicBarrier(2);
        Callable<Integer> pin = () -> {
            start.await(5, TimeUnit.SECONDS);
            return transaction.execute(status ->
                    favorites.insertIfAbsent(UUID.randomUUID(), owner.getId(), device.getId()));
        };

        try (var executor = Executors.newFixedThreadPool(2)) {
            var first = executor.submit(pin);
            var second = executor.submit(pin);
            assertThat(new Integer[] {first.get(10, TimeUnit.SECONDS), second.get(10, TimeUnit.SECONDS)})
                    .containsExactlyInAnyOrder(0, 1);
        }

        assertThat(favorites.findDeviceIdsByUserId(owner.getId())).containsExactly(device.getId());
    }
}
