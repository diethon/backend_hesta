package com.hesta.backend.service;

import com.hesta.backend.dto.response.HomeSummaryResponse;
import com.hesta.backend.enums.HomeRole;

import java.util.List;
import java.util.Map;
import java.util.UUID;

public interface HomeService {
    Map<String, Object> generateInvitation(UUID inviterId, UUID homeId, String email);
    Map<String, Object> generateInvitation(UUID inviterId, UUID homeId, String email, com.hesta.backend.dto.access.CreateInvitationRequest request);
    void joinHome(UUID userId, String codeOrToken);
    Object getHomeMembers(UUID userId, UUID homeId);
    
    Object getHomeRooms(UUID userId, UUID homeId);
    void createHomeRoom(UUID userId, UUID homeId, String roomName, String icon, java.math.BigDecimal layoutX, java.math.BigDecimal layoutY);
    List<HomeSummaryResponse> getUserHomes(UUID userId);
    void updateMemberRole(UUID ownerId, UUID homeId, UUID memberId, HomeRole newRole);
    void removeMember(UUID ownerId, UUID homeId, UUID memberId);
    /** An owner leaves the home on their own; the home must keep at least one other active owner. */
    void leaveHome(UUID ownerId, UUID homeId);
    Map<String, Object> createHome(UUID userId, String homeName);
    Map<String, Object> updateHome(UUID userId, UUID homeId, String newName);
}
