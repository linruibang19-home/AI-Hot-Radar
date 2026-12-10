package com.aihotradar.coreapi.admin;

import org.springframework.http.CacheControl;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class OperationsOverviewController {
    private final OperationsOverviewRepository overview;

    public OperationsOverviewController(OperationsOverviewRepository overview) {
        this.overview = overview;
    }

    @GetMapping("/api/v1/admin/operations/overview")
    public ResponseEntity<OperationsOverviewRepository.Snapshot> snapshot() {
        return ResponseEntity.ok().cacheControl(CacheControl.noStore()).body(overview.read());
    }
}
