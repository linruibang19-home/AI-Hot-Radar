package com.aihotradar.coreapi.admin;

import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.List;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;
import org.springframework.transaction.annotation.Transactional;

@Repository
public class SourceOperationsRepository {
    static final String SNAPSHOT_SQL =
            """
            WITH snapshot AS (SELECT statement_timestamp() AS as_of)
            SELECT snapshot.as_of, s.id, s.name, s.organization, s.priority, s.profile,
                   s.runtime_state, s.configured_enabled, s.operator_enabled, s.effective_enabled,
                   s.last_success_at, poll.*, gate.*
              FROM snapshot
              LEFT JOIN source s ON true
              LEFT JOIN LATERAL (
                  SELECT finished_at, status, discovered_count, fetched_count AS persisted_count,
                         accepted_count, rejected_count, http_status, error_code
                    FROM crawl_run
                   WHERE source_id = s.id
                     AND trigger_type = 'scheduled'
                     AND status IN ('SUCCESS', 'FAILED')
                     AND finished_at <= snapshot.as_of
                   ORDER BY finished_at DESC, id DESC
                   LIMIT 1
              ) poll ON true
              LEFT JOIN LATERAL (
                  SELECT count(*) FILTER (WHERE decision = 'ACCEPTED') AS gate_accepted,
                         count(*) FILTER (WHERE decision = 'METADATA_ONLY') AS gate_metadata_only,
                         count(*) FILTER (WHERE decision = 'REJECTED') AS gate_rejected
                    FROM fulltext_attempt
                   WHERE source_id = s.id
                     AND attempted_at > snapshot.as_of - interval '24 hours'
                     AND attempted_at <= snapshot.as_of
              ) gate ON true
             ORDER BY s.priority, s.id
            """;

    private final JdbcTemplate jdbc;

    public SourceOperationsRepository(JdbcTemplate jdbc) {
        this.jdbc = jdbc;
    }

    @Transactional(readOnly = true, timeout = 3)
    public Snapshot read() {
        return jdbc.query(
                SNAPSHOT_SQL,
                rows -> {
                    // The snapshot supplies a timestamp even when there are no registered sources.
                    rows.next();
                    var asOf = rows.getObject("as_of", OffsetDateTime.class);
                    var sources = new ArrayList<Source>();
                    do {
                        var id = rows.getString("id");
                        if (id == null) {
                            continue;
                        }
                        var finishedAt = rows.getObject("finished_at", OffsetDateTime.class);
                        var run = finishedAt == null ? null : new Poll(
                                finishedAt,
                                rows.getString("status"),
                                rows.getInt("discovered_count"),
                                rows.getInt("persisted_count"),
                                rows.getInt("accepted_count"),
                                rows.getInt("rejected_count"),
                                rows.getObject("http_status", Integer.class),
                                rows.getString("error_code"));
                        sources.add(new Source(
                                id,
                                rows.getString("name"),
                                rows.getString("organization"),
                                rows.getString("priority"),
                                rows.getString("profile"),
                                rows.getString("runtime_state"),
                                rows.getBoolean("configured_enabled"),
                                rows.getObject("operator_enabled", Boolean.class),
                                rows.getBoolean("effective_enabled"),
                                rows.getObject("last_success_at", OffsetDateTime.class),
                                run,
                                new Fulltext(
                                        rows.getLong("gate_accepted"),
                                        rows.getLong("gate_metadata_only"),
                                        rows.getLong("gate_rejected"))));
                    } while (rows.next());
                    return new Snapshot(asOf, List.copyOf(sources));
                });
    }

    public record Snapshot(OffsetDateTime asOf, List<Source> sources) {}

    public record Source(
            String id, String name, String organization, String priority, String profile,
            String runtimeState, boolean configuredEnabled, Boolean operatorEnabled,
            boolean effectiveEnabled, OffsetDateTime lastSuccessAt, Poll latestRun, Fulltext fulltext24h) {}

    public record Poll(
            OffsetDateTime finishedAt, String status, int discovered, int persisted, int accepted,
            int rejected, Integer httpStatus, String errorCode) {}

    public record Fulltext(long accepted, long metadataOnly, long rejected) {}
}
