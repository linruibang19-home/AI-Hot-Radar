-- Match the per-source snapshot's completed scheduled poll and stable tie-break.
CREATE INDEX idx_crawl_run_scheduled_finished
    ON crawl_run (source_id, finished_at DESC, id DESC)
    WHERE trigger_type = 'scheduled'
      AND status IN ('SUCCESS', 'FAILED');
