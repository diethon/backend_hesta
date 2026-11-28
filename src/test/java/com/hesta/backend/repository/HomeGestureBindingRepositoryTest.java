package com.hesta.backend.repository;

import com.hesta.backend.entity.DeviceGroup;
import com.hesta.backend.entity.GestureBindingDocument;
import com.hesta.backend.entity.Home;
import com.hesta.backend.entity.HomeGestureBinding;
import com.hesta.backend.entity.User;
import com.hesta.backend.enums.AuthProvider;
import jakarta.persistence.EntityManager;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.jdbc.AutoConfigureTestDatabase;
import org.springframework.boot.test.autoconfigure.orm.jpa.DataJpaTest;

import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;

@DataJpaTest
@AutoConfigureTestDatabase(replace = AutoConfigureTestDatabase.Replace.NONE)
class HomeGestureBindingRepositoryTest {
    @Autowired private UserRepository userRepository;
    @Autowired private HomeRepository homeRepository;
    @Autowired private HomeGestureBindingRepository bindingRepository;
    @Autowired private DeviceGroupRepository groupRepository;
    @Autowired private EntityManager entityManager;

    @Test
    void bindingDocumentRoundTripsThroughJsonColumnWithTypedValues() {
        Home home = home("gesture-owner@example.com");
        bindingRepository.saveAndFlush(HomeGestureBinding.builder()
                .homeId(home.getId())
                .context("GLOBAL")
                .bindings(new GestureBindingDocument(Map.of(
                        "RIGHT:FIST", new GestureBindingDocument.Value("POWER_OFF", null),
                        "LEFT:ROCK", new GestureBindingDocument.Value("RUN_SCENE", "11111111-1111-4111-8111-111111111111"))))
                .build());
        entityManager.clear();

        HomeGestureBinding loaded = bindingRepository.findByHomeIdAndContext(home.getId(), "GLOBAL").orElseThrow();

        assertThat(loaded.getBindings().getEntries())
                .containsEntry("RIGHT:FIST", new GestureBindingDocument.Value("POWER_OFF", null))
                .containsEntry("LEFT:ROCK",
                        new GestureBindingDocument.Value("RUN_SCENE", "11111111-1111-4111-8111-111111111111"));
        // values are the record type, not raw maps
        assertThat(loaded.getBindings().getEntries().get("LEFT:ROCK").action()).isEqualTo("RUN_SCENE");
        assertThat(loaded.getCreatedAt()).isNotNull();
    }

    @Test
    void deleteByHomeAndContextOnlyRemovesThatContext() {
        Home home = home("gesture-reset@example.com");
        bindingRepository.saveAndFlush(HomeGestureBinding.builder().homeId(home.getId()).context("LIGHT").build());
        bindingRepository.saveAndFlush(HomeGestureBinding.builder().homeId(home.getId()).context("CURTAIN").build());

        bindingRepository.deleteByHomeIdAndContext(home.getId(), "LIGHT");
        entityManager.flush();

        assertThat(bindingRepository.findByHomeId(home.getId()))
                .extracting(HomeGestureBinding::getContext).containsExactly("CURTAIN");
    }

    @Test
    void groupsByHomeAreListedByName() {
        Home home = home("gesture-groups@example.com");
        groupRepository.saveAndFlush(DeviceGroup.builder().home(home).name("Tầng 2").build());
        groupRepository.saveAndFlush(DeviceGroup.builder().home(home).name("Phòng khách").build());
        entityManager.clear();

        assertThat(groupRepository.findByHomeIdOrderByName(home.getId()))
                .extracting(DeviceGroup::getName).containsExactly("Phòng khách", "Tầng 2");
    }

    private Home home(String email) {
        User owner = userRepository.save(User.builder().fullName("Gesture Owner").email(email)
                .passwordHash("hash").provider(AuthProvider.LOCAL).build());
        return homeRepository.save(Home.builder().name("Gesture Home").createdBy(owner).build());
    }
}
