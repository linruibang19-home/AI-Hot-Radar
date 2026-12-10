package com.aihotradar.coreapi.admin;

import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.header;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.requestTo;
import static org.springframework.test.web.client.response.MockRestResponseCreators.withStatus;
import static org.springframework.test.web.client.response.MockRestResponseCreators.withSuccess;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import com.aihotradar.coreapi.observability.RequestIdFilter;
import java.util.Optional;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.test.web.client.MockRestServiceServer;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;
import org.springframework.web.client.RestClient;

class RagProfileControllerTest {
    private static final String PATH = "/api/v1/admin/operations/rag-profile";
    private static final String WORKER = "http://worker.test";
    private final RestClient.Builder builder = RestClient.builder().baseUrl(WORKER);
    private final MockRestServiceServer upstream = MockRestServiceServer.bindTo(builder).build();
    private final AdminTokens tokens = mock(AdminTokens.class);
    private final MockMvc mvc =
            MockMvcBuilders.standaloneSetup(new RagProfileController(builder.build(), "worker-example"))
                    .addFilters(new RequestIdFilter(), new AdminAuthFilter(tokens, mock(AdminAudit.class)))
                    .build();

    private void allowViewer() {
        when(tokens.resolve("viewer-example"))
                .thenReturn(Optional.of(new AdminPrincipal(UUID.randomUUID(), "viewer", AdminRole.VIEWER)));
    }

    @Test
    void anonymous_request_does_not_reach_the_worker() throws Exception {
        mvc.perform(get(PATH)).andExpect(status().isUnauthorized());
        upstream.verify();
    }

    @ParameterizedTest
    @CsvSource({"rag-profile,profile", "models,model-operations"})
    void reads_worker_with_service_credential_and_correlated_request_id(
            String adminPath, String workerPath) throws Exception {
        allowViewer();
        upstream.expect(requestTo(WORKER + "/internal/v1/rag/" + workerPath))
                .andExpect(header(HttpHeaders.AUTHORIZATION, "Bearer worker-example"))
                .andExpect(header(RequestIdFilter.REQUEST_ID_HEADER, "acceptance-fixture"))
                .andRespond(withSuccess("{\"generator\":\"fixture-model\"}", MediaType.APPLICATION_JSON));
        mvc.perform(get("/api/v1/admin/operations/" + adminPath)
                        .header(HttpHeaders.AUTHORIZATION, "Bearer viewer-example")
                        .header(RequestIdFilter.REQUEST_ID_HEADER, "acceptance-fixture"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.generator").value("fixture-model"))
                .andExpect(org.springframework.test.web.servlet.result.MockMvcResultMatchers
                        .header().string(HttpHeaders.CACHE_CONTROL, "no-store"));
        upstream.verify();
    }

    @Test
    void masks_worker_failure_without_returning_its_error_body() throws Exception {
        allowViewer();
        upstream.expect(requestTo(WORKER + "/internal/v1/rag/profile"))
                .andRespond(withStatus(HttpStatus.UNAUTHORIZED).body("private upstream body"));
        mvc.perform(get(PATH).header(HttpHeaders.AUTHORIZATION, "Bearer viewer-example"))
                .andExpect(status().isServiceUnavailable())
                .andExpect(org.springframework.test.web.servlet.result.MockMvcResultMatchers
                        .content().string(""));
        upstream.verify();
    }
}
