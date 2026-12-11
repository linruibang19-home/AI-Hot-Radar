package com.aihotradar.coreapi.admin;

import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.format.DateTimeParseException;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

@Component
public class BackupOverviewStatus {
    private static final int MAX_BYTES = 1024;
    private static final int MAX_AGE_SECONDS = 300;

    private final ObjectMapper json;
    private final Path statusFile;

    public BackupOverviewStatus(
            ObjectMapper json,
            @Value("${ahr.backup.status-file:/run/ahr-backup-status/status.json}") String statusFile) {
        this.json = json;
        this.statusFile = Path.of(statusFile);
    }

    public Backup read(Instant now) {
        if (!Files.isRegularFile(statusFile, LinkOption.NOFOLLOW_LINKS)) {
            return null;
        }
        try (var stream = Files.newInputStream(statusFile, LinkOption.NOFOLLOW_LINKS)) {
            var bytes = stream.readNBytes(MAX_BYTES + 1);
            if (bytes.length > MAX_BYTES) {
                return null;
            }
            var record = json.readTree(bytes);
            if (record == null || !record.path("observedAt").isTextual()
                    || !record.path("checksumStatus").isTextual()) {
                return null;
            }
            var observed = OffsetDateTime.parse(record.get("observedAt").textValue()).toInstant();
            if (observed.isBefore(now.minusSeconds(MAX_AGE_SECONDS)) || observed.isAfter(now.plusSeconds(5))) {
                return null;
            }
            var status = ChecksumStatus.valueOf(record.get("checksumStatus").textValue());
            var backupAt = record.path("backupAt");
            if (backupAt.isNull()) {
                return status == ChecksumStatus.UNVERIFIED ? new Backup(null, status) : null;
            }
            if (!backupAt.isTextual()) {
                return null;
            }
            var timestamp = OffsetDateTime.parse(backupAt.textValue());
            return timestamp.toInstant().isAfter(observed) ? null : new Backup(timestamp, status);
        } catch (IOException | DateTimeParseException | IllegalArgumentException exception) {
            return null;
        }
    }

    public enum ChecksumStatus {
        PASSED,
        FAILED,
        UNVERIFIED
    }

    public record Backup(OffsetDateTime backupAt, ChecksumStatus checksumStatus) {}
}
