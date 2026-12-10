package com.aihotradar.coreapi.admin;

import org.springframework.http.CacheControl;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class SourceOperationsController {
    private final SourceOperationsRepository sources;

    public SourceOperationsController(SourceOperationsRepository sources) {
        this.sources = sources;
    }

    @GetMapping("/api/v1/admin/operations/sources")
    public ResponseEntity<SourceOperationsRepository.Snapshot> snapshot() {
        return ResponseEntity.ok().cacheControl(CacheControl.noStore()).body(sources.read());
    }
}
