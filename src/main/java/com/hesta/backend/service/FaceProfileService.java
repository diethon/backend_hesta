package com.hesta.backend.service;

import com.hesta.backend.dto.request.FaceProfileUpdateRequest;
import com.hesta.backend.dto.request.FaceRecognitionReportRequest;
import com.hesta.backend.dto.request.FaceTrainingReportRequest;
import com.hesta.backend.dto.response.FaceProfileResponse;
import com.hesta.backend.dto.response.FaceRecognitionResultResponse;
import org.springframework.core.io.Resource;
import org.springframework.web.multipart.MultipartFile;

import java.util.List;
import java.util.UUID;

/**
 * Face AI profiles. The app uploads a short video of the person turning their head; the perception
 * service downloads it, learns the face (embeddings) and reports the training result, then reports
 * every recognition so the backend can open the person's door and log the access.
 */
public interface FaceProfileService {
    List<FaceProfileResponse> list(UUID userId, UUID homeId);

    FaceProfileResponse create(UUID userId, UUID homeId, String displayName, UUID memberUserId, UUID doorDeviceId,
                               boolean unlockEnabled, MultipartFile video);

    /** Record the face again (new video -> new training). */
    FaceProfileResponse replaceSample(UUID userId, UUID homeId, UUID profileId, MultipartFile video);

    FaceProfileResponse update(UUID userId, UUID homeId, UUID profileId, FaceProfileUpdateRequest request);

    void delete(UUID userId, UUID homeId, UUID profileId);

    /** The face video, for the perception service. */
    FaceSample loadSample(UUID userId, UUID homeId, UUID profileId);

    FaceProfileResponse reportTraining(UUID userId, UUID homeId, UUID profileId, FaceTrainingReportRequest request);

    FaceRecognitionResultResponse reportRecognition(UUID userId, UUID homeId, FaceRecognitionReportRequest request);

    record FaceSample(Resource resource, String contentType, String fileName, int sampleVersion) {
    }
}
