package com.aihotradar.coreapi.admin;

import java.time.OffsetDateTime;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;
import org.springframework.transaction.annotation.Transactional;

/** Projects operational facts without returning question text or backup files. */
@Repository
public class OperationsOverviewRepository {
    static final String SNAPSHOT_SQL =
            """
            WITH snapshot AS (SELECT statement_timestamp() AS as_of),
            crawl AS (
                SELECT count(*) FILTER (WHERE status = 'SUCCESS') AS succeeded,
                       count(*) FILTER (WHERE status = 'FAILED') AS failed,
                       max(finished_at) AS latest_crawl
                  FROM crawl_run, snapshot
                 WHERE trigger_type = 'scheduled'
                   AND status IN ('SUCCESS', 'FAILED')
                   AND finished_at > as_of - interval '1 hour'
                   AND finished_at <= as_of
            )
            SELECT snapshot.as_of, crawl.*,
                   daily.period_key, daily.published_at,
                   rag.status AS rag_status, rag.model, rag.completed_at, rag.cache_replay
              FROM snapshot CROSS JOIN crawl
              LEFT JOIN LATERAL (
                  SELECT period_key, published_at
                    FROM report
                   WHERE period_type = 'daily' AND status = 'PUBLISHED'
                   ORDER BY period_key DESC
                   LIMIT 1
              ) daily ON true
              LEFT JOIN LATERAL (
                  SELECT CASE WHEN metrics ->> 'route' = 'clarification' THEN 'CLARIFICATION'
                              ELSE status END AS status,
                         nullif(model_meta ->> 'model', '') AS model, completed_at,
                         coalesce(metrics -> 'cache' ->> 'outcome' IN ('exact', 'semantic'), false)
                            AS cache_replay
                    FROM rag_query
                   WHERE rag_query.status IN ('ANSWERED', 'REFUSED', 'FAILED')
                     AND completed_at <= snapshot.as_of
                   ORDER BY completed_at DESC, id DESC
                   LIMIT 1
              ) rag ON true
            """;

    private final JdbcTemplate jdbc;

    public OperationsOverviewRepository(JdbcTemplate jdbc) {
        this.jdbc = jdbc;
    }

    @Transactional(readOnly = true, timeout = 3)
    public Snapshot read() {
        return jdbc.queryForObject(
                SNAPSHOT_SQL,
                (row, index) -> {
                    var asOf = row.getObject("as_of", OffsetDateTime.class);
                    var crawl =
                            new Crawl(
                                    row.getLong("succeeded"),
                                    row.getLong("failed"),
                                    row.getObject("latest_crawl", OffsetDateTime.class));
                    var periodKey = row.getString("period_key");
                    var daily =
                            periodKey == null
                                    ? null
                                    : new DailyReport(
                                            periodKey, row.getObject("published_at", OffsetDateTime.class));
                    var status = row.getString("rag_status");
                    var rag =
                            status == null
                                    ? null
                                    : new Rag(
                                            status,
                                            row.getString("model"),
                                            row.getObject("completed_at", OffsetDateTime.class),
                                            row.getBoolean("cache_replay"));
                    return new Snapshot(asOf, crawl, daily, rag);
                });
    }

    public record Snapshot(OffsetDateTime asOf, Crawl crawl, DailyReport dailyReport, Rag rag) {}

    public record Crawl(long succeeded, long failed, OffsetDateTime latestCompletedAt) {}

    public record DailyReport(String periodKey, OffsetDateTime publishedAt) {}

    public record Rag(String status, String model, OffsetDateTime completedAt, boolean cacheReplay) {}
}
