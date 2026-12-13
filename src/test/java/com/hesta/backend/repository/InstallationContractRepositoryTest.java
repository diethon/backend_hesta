package com.hesta.backend.repository;

import com.hesta.backend.entity.Home;
import com.hesta.backend.entity.InstallationContract;
import com.hesta.backend.entity.InstallationContractItem;
import com.hesta.backend.entity.User;
import com.hesta.backend.enums.AuthProvider;
import com.hesta.backend.enums.InstallationContractStatus;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.jdbc.AutoConfigureTestDatabase;
import org.springframework.boot.test.autoconfigure.orm.jpa.DataJpaTest;

import java.util.List;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;

@DataJpaTest
@AutoConfigureTestDatabase(replace = AutoConfigureTestDatabase.Replace.NONE)
class InstallationContractRepositoryTest {
    @Autowired private InstallationContractRepository contracts;
    @Autowired private HomeRepository homes;
    @Autowired private UserRepository users;

    @Test
    void cameraHandoverUsesFinalItemsAndFallsBackToLegacyPackageOnlyWithoutItems() {
        User owner = users.save(User.builder().fullName("Owner").email("owner@example.test")
                .passwordHash("hash").provider(AuthProvider.LOCAL).build());
        UUID addon = contract(owner, "EXPANSION_UPGRADE", "CAMERA_AI", InstallationContractStatus.HANDED_OVER);
        UUID legacy = contract(owner, "SAFETY_EDGE_AI", null, InstallationContractStatus.HANDED_OVER);
        UUID revised = contract(owner, "SAFETY_EDGE_AI", "LIGHT", InstallationContractStatus.HANDED_OVER);
        UUID pending = contract(owner, "SAFETY_EDGE_AI", "CAMERA", InstallationContractStatus.INSTALLING);

        assertThat(contracts.findHomeIdsWithCamera(List.of(addon, legacy, revised, pending)))
                .containsExactlyInAnyOrder(addon, legacy);
        assertThat(contracts.findHomeIdsWithCamera(List.of(revised))).isEmpty();
    }

    private UUID contract(User owner, String packageCode, String deviceType, InstallationContractStatus status) {
        Home home = homes.save(Home.builder().name("Home").createdBy(owner).build());
        InstallationContract contract = new InstallationContract();
        contract.setHome(home);
        contract.setCode(home.getId().toString().substring(0, 20));
        contract.setCustomerName("Owner");
        contract.setCustomerEmail(owner.getEmail());
        contract.setCustomerPhone("0000000000");
        contract.setInstallAddress("Test");
        contract.setProviderCompanyName("Test");
        contract.setProviderTaxCode("Test");
        contract.setProviderAddress("Test");
        contract.setProviderRepresentative("Test");
        contract.setProviderHotline("0000000000");
        contract.setProviderEmail("provider@example.test");
        contract.setBankName("Test");
        contract.setBankAccountNumber("0000000000");
        contract.setBankAccountHolder("Test");
        contract.setTermsTitle("Test");
        contract.setPackageCode(packageCode);
        contract.setStatus(status);
        if (deviceType != null) {
            contract.replaceItems(List.of(InstallationContractItem.builder()
                    .deviceName(deviceType).deviceType(deviceType).build()));
        }
        contracts.save(contract);
        return home.getId();
    }
}
