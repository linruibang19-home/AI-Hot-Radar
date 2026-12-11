package com.aihotradar.coreapi.admin;

import java.time.Instant;
import java.time.OffsetDateTime;
import org.springframework.http.CacheControl;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class OperationsOverviewController {
    private final OperationsOverviewRepository overview;
    private final BackupOverviewStatus backup;

    public OperationsOverviewController(OperationsOverviewRepository overview, BackupOverviewStatus backup) {
        this.overview = overview;
        this.backup = backup;
    }

    @GetMapping("/api/v1/admin/operations/overview")
    public ResponseEntity<Snapshot> snapshot() {
        var data = overview.read();
        var snapshot = new Snapshot(data.asOf(), data.crawl(), data.dailyReport(), data.rag(), backup.read(Instant.now()));
        return ResponseEntity.ok().cacheControl(CacheControl.noStore()).body(snapshot);
    }

    public record Snapshot(
            OffsetDateTime asOf,
            OperationsOverviewRepository.Crawl crawl,
            OperationsOverviewRepository.DailyReport dailyReport,
            OperationsOverviewRepository.Rag rag,
            BackupOverviewStatus.Backup backup) {}
}
