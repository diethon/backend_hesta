package com.hesta.backend.service;

import com.hesta.backend.dto.request.AdminCreateDeviceRequest;
import com.hesta.backend.dto.request.DeviceBatchGenerateQrRequest;
import com.hesta.backend.dto.response.AdminDeviceCreatedResponse;
import com.hesta.backend.dto.response.DeviceBatchGenerateQrResponse;
import com.hesta.backend.dto.response.DeviceResponse;
import com.hesta.backend.dto.response.QrInfoResponse;
import com.hesta.backend.entity.DeviceCatalog;
import com.hesta.backend.enums.DeviceStatus;
import com.hesta.backend.repository.DeviceCatalogRepository;
import com.hesta.backend.repository.DeviceRepository;
import com.hesta.backend.repository.EdgeNodeRepository;
import com.hesta.backend.service.impl.DeviceCatalogServiceImpl;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.ArgumentCaptor;
import org.mockito.InjectMocks;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;

import java.util.List;
import java.util.Optional;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

@ExtendWith(MockitoExtension.class)
class DeviceCatalogServiceTest {

    @Mock DeviceCatalogRepository catalogRepository;
    @Mock DeviceRepository deviceRepository;
    @Mock EdgeNodeRepository edgeNodeRepository;
    @Mock DeviceOnboardingService onboardingService;
    @Mock CloudinaryService cloudinaryService;

    @InjectMocks DeviceCatalogServiceImpl catalogService;

    @Test
    @DisplayName("batchGenerateQr skips serials held by soft-deleted devices and existing edge nodes")
    void batchGenerateQr_SkipsSoftDeletedSerialAndExistingEdgeNode() {
        UUID adminId = UUID.randomUUID();
        UUID catalogId = UUID.randomUUID();

        DeviceCatalog catalog = DeviceCatalog.builder()
                .id(catalogId)
                .name("Ổ Cắm Thông Minh HESTA PowerPlug")
                .deviceType("SMART_PLUG")
                .modelCode("HESTA-PLUG-01")
                .serialPrefix("HESTA-PLUG-")
                .isActive(true)
                .build();

        when(catalogRepository.findById(catalogId)).thenReturn(Optional.of(catalog));
        // Includes soft-deleted HESTA-PLUG-0002
        when(deviceRepository.findAllSerialNumbersStartingWithIncludingDeleted("HESTA-PLUG-"))
                .thenReturn(List.of("HESTA-PLUG-0001", "HESTA-PLUG-0002"));
        when(deviceRepository.existsBySerialNumberIncludingDeleted("HESTA-PLUG-0003")).thenReturn(false);
        // Simulate an orphaned edge node with node-hesta-plug-0003 already present
        when(edgeNodeRepository.existsByNodeCode("node-hesta-plug-0003")).thenReturn(true);
        when(deviceRepository.existsBySerialNumberIncludingDeleted("HESTA-PLUG-0004")).thenReturn(false);
        when(edgeNodeRepository.existsByNodeCode("node-hesta-plug-0004")).thenReturn(false);

        when(onboardingService.adminCreateDevice(eq(adminId), any(AdminCreateDeviceRequest.class)))
                .thenAnswer(inv -> {
                    AdminCreateDeviceRequest req = inv.getArgument(1);
                    return AdminDeviceCreatedResponse.builder()
                            .device(DeviceResponse.builder()
                                    .id(UUID.randomUUID())
                                    .name(req.getName())
                                    .serialNumber(req.getSerialNumber())
                                    .status(DeviceStatus.UNCLAIMED.name())
                                    .build())
                            .qr(QrInfoResponse.builder().payload("syna://device/register?token=tok").token("tok").build())
                            .build();
                });

        when(deviceRepository.countByCatalogId(catalogId)).thenReturn(2L);
        when(deviceRepository.countByCatalogIdAndStatus(catalogId, DeviceStatus.UNCLAIMED)).thenReturn(1L);

        DeviceBatchGenerateQrResponse response = catalogService.batchGenerateQr(
                adminId,
                DeviceBatchGenerateQrRequest.builder().catalogId(catalogId).quantity(1).build()
        );

        ArgumentCaptor<AdminCreateDeviceRequest> captor = ArgumentCaptor.forClass(AdminCreateDeviceRequest.class);
        verify(onboardingService).adminCreateDevice(eq(adminId), captor.capture());

        assertThat(captor.getValue().getSerialNumber()).isEqualTo("HESTA-PLUG-0004");
        assertThat(response.getGeneratedCount()).isEqualTo(1);
        assertThat(response.getItems()).hasSize(1);
        assertThat(response.getItems().get(0).getDevice().getSerialNumber()).isEqualTo("HESTA-PLUG-0004");
    }
}

