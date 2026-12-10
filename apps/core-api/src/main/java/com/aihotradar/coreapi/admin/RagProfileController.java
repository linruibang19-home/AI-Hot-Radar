package com.aihotradar.coreapi.admin;

import com.aihotradar.coreapi.observability.RequestIdFilter;
import com.fasterxml.jackson.databind.JsonNode;
import java.net.http.HttpClient;
import java.time.Duration;
import org.slf4j.MDC;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.CacheControl;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.http.client.JdkClientHttpRequestFactory;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.client.RestClient;
import org.springframework.web.client.RestClientException;

/** Authenticated read-through of the running AI worker's profile. */
@RestController
public class RagProfileController {
    private final RestClient worker;
    private final String token;

    @Autowired
    public RagProfileController(
            @Value("${WORKER_BASE_URL:http://ai-service:8000}") String workerUrl,
            @Value("${INTERNAL_SERVICE_TOKEN:}") String token) {
        this(workerClient(workerUrl), token);
    }

    RagProfileController(RestClient worker, String token) {
        this.worker = worker;
        this.token = token;
    }

    private static RestClient workerClient(String workerUrl) {
        var factory =
                new JdkClientHttpRequestFactory(
                        HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(1)).build());
        factory.setReadTimeout(Duration.ofSeconds(3));
        return RestClient.builder().baseUrl(workerUrl).requestFactory(factory).build();
    }

    @GetMapping("/api/v1/admin/operations/rag-profile")
    public ResponseEntity<JsonNode> profile() {
        return readWorker("/internal/v1/rag/profile");
    }

    @GetMapping("/api/v1/admin/operations/models")
    public ResponseEntity<JsonNode> models() {
        return readWorker("/internal/v1/rag/model-operations");
    }

    private ResponseEntity<JsonNode> readWorker(String path) {
        if (!token.isBlank()) {
            try {
                var profile =
                        worker.get()
                                .uri(path)
                                .headers(
                                        headers -> {
                                            headers.setBearerAuth(token);
                                            var requestId = MDC.get(RequestIdFilter.MDC_KEY);
                                            if (requestId != null) {
                                                headers.set(RequestIdFilter.REQUEST_ID_HEADER, requestId);
                                            }
                                        })
                                .retrieve()
                                .body(JsonNode.class);
                if (profile != null && profile.isObject()) {
                    return ResponseEntity.ok().cacheControl(CacheControl.noStore()).body(profile);
                }
            } catch (RestClientException failure) {
                // Upstream errors can include private diagnostic details.
                return unavailable();
            }
        }
        return unavailable();
    }

    private ResponseEntity<JsonNode> unavailable() {
        return ResponseEntity.status(HttpStatus.SERVICE_UNAVAILABLE)
                .cacheControl(CacheControl.noStore())
                .build();
    }
}
