package com.aihotradar.coreapi.admin;

import static org.assertj.core.api.Assertions.assertThat;

import com.fasterxml.jackson.databind.ObjectMapper;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Instant;
import java.time.OffsetDateTime;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.EnumSource;

class BackupOverviewStatusTest {
    private static final Instant NOW = Instant.parse("2026-12-11T08:00:00Z");
    private static final String BACKUP_AT = "2026-12-10T15:58:49Z";

    @TempDir Path directory;

    @ParameterizedTest
    @EnumSource(BackupOverviewStatus.ChecksumStatus.class)
    void reads_a_fresh_observation(BackupOverviewStatus.ChecksumStatus status) throws Exception {
        var file = directory.resolve("status.json");
        Files.writeString(file, """
                {"backupAt":"%s","checksumStatus":"%s","observedAt":"%s","path":"/private/file"}
                """.formatted(BACKUP_AT, status, NOW));
        var reader = new BackupOverviewStatus(new ObjectMapper(), file.toString());
        assertThat(reader.read(NOW)).isEqualTo(new BackupOverviewStatus.Backup(
                OffsetDateTime.parse(BACKUP_AT), status));
    }

    @Test
    void ignores_unavailable_or_invalid_results() throws Exception {
        var file = directory.resolve("status.json");
        var reader = new BackupOverviewStatus(new ObjectMapper(), file.toString());
        assertThat(reader.read(NOW)).isNull();
        for (var payload : new String[] {
            "{incomplete", "x".repeat(1025),
            """
            {"backupAt":"2026-12-10T15:58:49Z","checksumStatus":"PASSED","observedAt":"2026-12-11T07:50:00Z"}
            """,
            """
            {"backupAt":null,"checksumStatus":"PASSED","observedAt":"2026-12-11T08:00:00Z"}
            """,
            """
            {"backupAt":"2026-12-11T09:00:00Z","checksumStatus":"FAILED","observedAt":"2026-12-11T08:00:00Z"}
            """,
            """
            {"backupAt":null,"checksumStatus":"PASSED","observedAt":"2026-12-11T10:00:00Z"}
            """
        }) {
            Files.writeString(file, payload);
            assertThat(reader.read(NOW)).isNull();
        }

        Files.writeString(file, """
                {"backupAt":null,"checksumStatus":"UNVERIFIED","observedAt":"2026-12-11T08:00:00Z"}
                """);
        assertThat(reader.read(NOW)).isEqualTo(
                new BackupOverviewStatus.Backup(null, BackupOverviewStatus.ChecksumStatus.UNVERIFIED));
    }
}
