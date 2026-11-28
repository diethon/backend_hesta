package com.hesta.backend.service;

import com.hesta.backend.dto.request.CreateAutomationRuleRequest;
import com.hesta.backend.dto.response.MlModelStatusResponse;
import com.hesta.backend.dto.response.RecommendationResponse;

import java.time.OffsetDateTime;
import java.util.List;
import java.util.UUID;

public interface RecommendationService {
    List<RecommendationResponse> generate(UUID userId, UUID homeId, OffsetDateTime from, OffsetDateTime to);

    List<RecommendationResponse> generateForSystem(UUID homeId, OffsetDateTime from, OffsetDateTime to);

    List<RecommendationResponse> list(UUID userId, UUID homeId);

    RecommendationResponse getTopRecommendation(UUID userId, UUID homeId);

    /** Creates the rule and marks the recommendation accepted; {@code editedRule} (nullable) replaces the proposed rule. */
    RecommendationResponse approve(UUID userId, UUID homeId, UUID recommendationId, CreateAutomationRuleRequest editedRule);

    RecommendationResponse reject(UUID userId, UUID homeId, UUID recommendationId);

    RecommendationResponse dismiss(UUID userId, UUID homeId, UUID recommendationId);

    MlModelStatusResponse getModelStatus(UUID userId, UUID homeId);

    MlModelStatusResponse triggerRetraining(UUID userId, UUID homeId);
}
