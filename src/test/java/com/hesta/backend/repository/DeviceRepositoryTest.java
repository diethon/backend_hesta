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

import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;

@DataJpaTest
@AutoConfigureTestDatabase(replace = AutoConfigureTestDatabase.Replace.NONE)
class DeviceRepositoryTest {
    @Autowired private UserRepository users;
    @Autowired private HomeRepository homes;
    @Autowired private RoomRepository rooms;
    @Autowired private EdgeNodeRepository edgeNodes;
    @Autowired private DeviceRepository devices;

    @Test
    void nativeSerialAndLocalIdQueriesSeeSoftDeletedDevices() {
        var node = edgeNodes.save(com.hesta.backend.entity.EdgeNode.builder()
                .nodeCode("node-hesta-plug-0002")
                .status(com.hesta.backend.enums.EdgeNodeStatus.OFFLINE)
                .build());

        devices.saveAndFlush(Device.builder()
                .name("Deleted Plug")
                .deviceType("SMART_PLUG")
                .serialNumber("HESTA-PLUG-0002")
                .localId("dev-hesta-plug-0002")
                .node(node)
                .status(DeviceStatus.OFFLINE)
                .currentState(Map.of())
                .isDeleted(true)
                .build());

        assertThat(devices.findSerialNumbersStartingWith("HESTA-PLUG-")).isEmpty();
        assertThat(devices.existsBySerialNumber("HESTA-PLUG-0002")).isFalse();

        assertThat(devices.findAllSerialNumbersStartingWithIncludingDeleted("HESTA-PLUG-"))
                .containsExactly("HESTA-PLUG-0002");
        assertThat(devices.existsBySerialNumberIncludingDeleted("HESTA-PLUG-0002")).isTrue();
        assertThat(devices.existsByNodeIdAndLocalIdIncludingDeleted(node.getId(), "dev-hesta-plug-0002")).isTrue();
    }

    @Test
    void findsDevicesThroughRoomHomeInNameOrder() {
        User owner = users.save(User.builder().fullName("Owner").email("device-repository@example.com")
                .passwordHash("hash").provider(AuthProvider.LOCAL).build());
        Home home = homes.save(Home.builder().name("Home").createdBy(owner).build());
        Home otherHome = homes.save(Home.builder().name("Other").createdBy(owner).build());
        Room room = rooms.save(Room.builder().home(home).name("Living room").build());
        Room otherRoom = rooms.save(Room.builder().home(otherHome).name("Living room").build());

        Device lamp = saveDevice(room, "Z lamp");
        saveDevice(room, "A fan");
        saveDevice(otherRoom, "Other device");

        assertThat(devices.findAllByRoom_Home_IdOrderByNameAsc(home.getId()))
                .extracting(Device::getName).containsExactly("A fan", "Z lamp");
        assertThat(devices.findByHomeId(home.getId()))
                .extracting(Device::getName).containsExactlyInAnyOrder("A fan", "Z lamp");
        assertThat(devices.findByRoomId(room.getId()))
                .extracting(Device::getName).containsExactlyInAnyOrder("A fan", "Z lamp");
        assertThat(devices.findByIdWithRoomHome(lamp.getId()).orElseThrow()
                .getRoom().getHome().getId()).isEqualTo(home.getId());
    }

    private Device saveDevice(Room room, String name) {
        return devices.save(Device.builder().room(room).name(name).deviceType("LIGHT")
                .status(DeviceStatus.UNKNOWN).currentState(Map.of()).build());
    }
}
