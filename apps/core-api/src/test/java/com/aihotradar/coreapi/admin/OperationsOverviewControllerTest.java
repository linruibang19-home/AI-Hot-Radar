package com.aihotradar.coreapi.admin;

import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.header;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import com.fasterxml.jackson.databind.SerializationFeature;
import java.time.OffsetDateTime;
import java.util.Optional;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpHeaders;
import org.springframework.http.converter.json.Jackson2ObjectMapperBuilder;
import org.springframework.http.converter.json.MappingJackson2HttpMessageConverter;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

class OperationsOverviewControllerTest {
    private static final String PATH = "/api/v1/admin/operations/overview";
    private final OperationsOverviewRepository overview = mock(OperationsOverviewRepository.class);
    private final BackupOverviewStatus backup = mock(BackupOverviewStatus.class);
    private final AdminTokens tokens = mock(AdminTokens.class);
    private final MockMvc mvc =
            MockMvcBuilders.standaloneSetup(new OperationsOverviewController(overview, backup))
                    .addFilters(new AdminAuthFilter(tokens, mock(AdminAudit.class)))
                    .setMessageConverters(
                            new MappingJackson2HttpMessageConverter(
                                    Jackson2ObjectMapperBuilder.json()
                                            .featuresToDisable(SerializationFeature.WRITE_DATES_AS_TIMESTAMPS)
                                            .build()))
                    .build();

    @Test
    void missing_bearer_cannot_read_the_snapshot() throws Exception {
        mvc.perform(get(PATH)).andExpect(status().isUnauthorized());
        verifyNoInteractions(overview);
        verifyNoInteractions(backup);
    }

    @Test
    void viewer_can_read_an_empty_snapshot_without_caching() throws Exception {
        var viewer = new AdminPrincipal(UUID.randomUUID(), "viewer", AdminRole.VIEWER);
        when(tokens.resolve("viewer-example")).thenReturn(Optional.of(viewer));
        when(overview.read())
                .thenReturn(
                        new OperationsOverviewRepository.Snapshot(
                                OffsetDateTime.parse("2026-12-11T07:00:00Z"),
                                new OperationsOverviewRepository.Crawl(0, 0, null),
                                null,
                                null));

        mvc.perform(get(PATH).header(HttpHeaders.AUTHORIZATION, "Bearer viewer-example"))
                .andExpect(status().isOk())
                .andExpect(header().string(HttpHeaders.CACHE_CONTROL, "no-store"))
                .andExpect(jsonPath("$.asOf").value("2026-12-11T07:00:00Z"))
                .andExpect(jsonPath("$.crawl.succeeded").value(0))
                .andExpect(jsonPath("$.dailyReport").isEmpty())
                .andExpect(jsonPath("$.rag").isEmpty())
                .andExpect(jsonPath("$.backup").isEmpty());

        when(backup.read(any())).thenReturn(
                new BackupOverviewStatus.Backup(
                        OffsetDateTime.parse("2026-12-10T15:58:49Z"), BackupOverviewStatus.ChecksumStatus.PASSED));
        mvc.perform(get(PATH).header(HttpHeaders.AUTHORIZATION, "Bearer viewer-example"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.backup.backupAt").value("2026-12-10T15:58:49Z"))
                .andExpect(jsonPath("$.backup.checksumStatus").value("PASSED"))
                .andExpect(jsonPath("$.backup.path").doesNotExist())
                .andExpect(jsonPath("$.backup.sha256").doesNotExist());
    }
}
