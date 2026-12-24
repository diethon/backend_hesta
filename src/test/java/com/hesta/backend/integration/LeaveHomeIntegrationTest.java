package com.hesta.backend.integration;

import com.hesta.backend.entity.Home;
import com.hesta.backend.entity.HomeMember;
import com.hesta.backend.entity.User;
import com.hesta.backend.enums.AccountStatus;
import com.hesta.backend.enums.HomeRole;
import com.hesta.backend.exception.ErrorCode;
import com.hesta.backend.repository.HomeMemberRepository;
import com.hesta.backend.repository.HomeRepository;
import com.hesta.backend.repository.UserRepository;
import com.hesta.backend.security.CustomUserDetails;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.authority.SimpleGrantedAuthority;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.ResultActions;

import java.util.List;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.springframework.security.test.web.servlet.request.SecurityMockMvcRequestPostProcessors.authentication;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.delete;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

@SpringBootTest
@AutoConfigureMockMvc
class LeaveHomeIntegrationTest {

    @Autowired
    private MockMvc mockMvc;
    @Autowired
    private UserRepository userRepository;
    @Autowired
    private HomeRepository homeRepository;
    @Autowired
    private HomeMemberRepository homeMemberRepository;

    @Test
    void ownerLeaves_ThenLastOwnerIsBlocked() throws Exception {
        User creator = saveUser();
        User secondOwner = saveUser();
        User member = saveUser();
        Home home = homeRepository.save(Home.builder().name("Nhà Test").createdBy(creator).build());
        join(home, creator, HomeRole.OWNER);
        join(home, secondOwner, HomeRole.OWNER);
        join(home, member, HomeRole.MEMBER);

        leave(member, home).andExpect(status().isForbidden());

        leave(creator, home).andExpect(status().isOk()).andExpect(jsonPath("$.code").value(1000));
        assertThat(homeMemberRepository.existsByHomeIdAndUserId(home.getId(), creator.getId())).isFalse();
        assertThat(homeRepository.findById(home.getId()).orElseThrow().getCreatedBy().getId())
                .isEqualTo(secondOwner.getId());

        leave(secondOwner, home).andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.code").value(ErrorCode.LAST_OWNER_REQUIRED.getCode()));
        assertThat(homeMemberRepository.existsByHomeIdAndUserId(home.getId(), secondOwner.getId())).isTrue();
    }

    private User saveUser() {
        return userRepository.save(User.builder()
                .email("leave-" + UUID.randomUUID() + "@hesta.test").passwordHash("x").fullName("Test").build());
    }

    private void join(Home home, User user, HomeRole role) {
        homeMemberRepository.save(HomeMember.builder().home(home).user(user).role(role).build());
    }

    private ResultActions leave(User user, Home home) throws Exception {
        CustomUserDetails details = new CustomUserDetails(user.getId(), user.getEmail(), "x",
                AccountStatus.ACTIVE, List.of(new SimpleGrantedAuthority("ROLE_USER")));
        return mockMvc.perform(delete("/api/v1/homes/{homeId}/members/me", home.getId())
                .with(authentication(new UsernamePasswordAuthenticationToken(details, null, details.getAuthorities()))));
    }
}
