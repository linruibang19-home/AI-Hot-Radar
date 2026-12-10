package com.aihotradar.coreapi.admin;

import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.header;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import com.fasterxml.jackson.databind.SerializationFeature;
import java.time.OffsetDateTime;
import java.util.List;
import java.util.Optional;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpHeaders;
import org.springframework.http.converter.json.Jackson2ObjectMapperBuilder;
import org.springframework.http.converter.json.MappingJackson2HttpMessageConverter;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

class SourceOperationsControllerTest {
    private static final String PATH = "/api/v1/admin/operations/sources";
    private final SourceOperationsRepository sources = mock(SourceOperationsRepository.class);
    private final AdminTokens tokens = mock(AdminTokens.class);
    private final MockMvc mvc =
            MockMvcBuilders.standaloneSetup(new SourceOperationsController(sources))
                    .addFilters(new AdminAuthFilter(tokens, mock(AdminAudit.class)))
                    .setMessageConverters(
                            new MappingJackson2HttpMessageConverter(
                                    Jackson2ObjectMapperBuilder.json()
                                            .featuresToDisable(SerializationFeature.WRITE_DATES_AS_TIMESTAMPS)
                                            .build()))
                    .build();

    @Test
    void resolves_credentials_before_accessing_the_database() throws Exception {
        mvc.perform(get(PATH)).andExpect(status().isUnauthorized());
        verifyNoInteractions(sources);
    }

    @Test
    void viewer_reads_effective_configuration_and_separate_run_and_gate_counts() throws Exception {
        var viewer = new AdminPrincipal(UUID.randomUUID(), "viewer", AdminRole.VIEWER);
        when(tokens.resolve("viewer-example")).thenReturn(Optional.of(viewer));
        var asOf = OffsetDateTime.parse("2026-12-11T07:00:00Z");
        var poll = new SourceOperationsRepository.Poll(asOf.minusMinutes(3), "SUCCESS", 8, 2, 3, 1, 200, null);
        var source = new SourceOperationsRepository.Source(
                "example", "Example", "Example", "P0", "docs_changelog",
                "ACTIVE", true, false, false, poll.finishedAt(), poll,
                new SourceOperationsRepository.Fulltext(7, 4, 2));
        when(sources.read()).thenReturn(new SourceOperationsRepository.Snapshot(asOf, List.of(source)));

        mvc.perform(get(PATH).header(HttpHeaders.AUTHORIZATION, "Bearer viewer-example"))
                .andExpect(status().isOk())
                .andExpect(header().string(HttpHeaders.CACHE_CONTROL, "no-store"))
                .andExpect(jsonPath("$.asOf").value("2026-12-11T07:00:00Z"))
                .andExpect(jsonPath("$.sources[0].runtimeState").value("ACTIVE"))
                .andExpect(jsonPath("$.sources[0].operatorEnabled").value(false))
                .andExpect(jsonPath("$.sources[0].effectiveEnabled").value(false))
                .andExpect(jsonPath("$.sources[0].latestRun.accepted").value(3))
                .andExpect(jsonPath("$.sources[0].latestRun.persisted").value(2))
                .andExpect(jsonPath("$.sources[0].fulltext24h.accepted").value(7))
                .andExpect(jsonPath("$.sources[0].fulltext24h.metadataOnly").value(4));
    }
}
