package com.aihotradar.coreapi.content;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Optional;
import java.util.UUID;
import org.junit.jupiter.api.Test;

class ReportControllerTest {

    @Test
    void public_reader_lists_only_published_reports() {
        assertThat(ReportRepository.LIST_SQL)
                .contains("period_type = :period")
                .contains("status = 'PUBLISHED'");
    }

    @Test
    void public_reader_detail_requires_a_published_report() {
        assertThat(ReportRepository.DETAIL_SQL)
                .contains("period_key = :key")
                .contains("status = 'PUBLISHED'");
    }

    @Test
    void detail_read_model_uses_report_item_provenance_instead_of_parsing_markdown() {
        assertThat(ReportRepository.ITEMS_SQL)
                .contains("FROM report_item")
                .contains("JOIN content_item")
                .contains("JOIN source")
                .contains("LEFT JOIN story")
                .contains("ORDER BY ri.position");
    }

    @Test
    void report_links_require_the_same_public_story_as_the_detail_page() {
        String sql = ReportRepository.ITEMS_SQL;
        assertThat(sql)
                .contains("CASE WHEN", "THEN st.slug END AS story_slug", ":minConfidence");
        assertThat(sql).contains(StoryRepository.PUBLIC_STORY);
        assertThat(StoryRepository.LIST_FILTER).contains(StoryRepository.PUBLIC_STORY);
        assertThat(StoryRepository.DETAIL_FILTER).contains(StoryRepository.PUBLIC_STORY);
    }

    @Test
    void sections_keep_the_persisted_order_and_use_reader_labels() {
        List<ReportService.ReportSection> sections =
                ReportService.groupSections(
                        List.of(
                                entry("model_release", "a", "source-a", "primary", "story-a"),
                                entry("model_release", "b", "source-b", "community", "story-a"),
                                entry("research", "c", "source-a", "primary", null)));

        assertThat(sections).extracting(ReportService.ReportSection::key)
                .containsExactly("model_release", "research");
        assertThat(sections).extracting(ReportService.ReportSection::label)
                .containsExactly("模型发布", "研究进展");
        assertThat(sections.getFirst().count()).isEqualTo(2);
    }

    @Test
    void report_keeps_unlinked_articles_and_counts_shared_groups_once() {
        UUID reportId = UUID.randomUUID();
        UUID group = UUID.randomUUID();
        var repository = mock(ReportRepository.class);
        when(repository.findPublished("daily", "2026-12-12"))
                .thenReturn(Optional.of(new ReportRepository.ReportRow(
                        reportId, "2026-12-12", "日报", "摘要", "短报告", 5,
                        null, null, null, "PUBLISHED", null)));
        when(repository.findEntries(reportId)).thenReturn(List.of(
                row(0, "a", group, null),
                row(1, "a", group, null),
                row(2, "b", null, null),
                row(3, "b", null, null),
                row(4, "c", UUID.randomUUID(), "public-story")));
        when(repository.navigation("daily", "2026-12-12"))
                .thenReturn(new ReportRepository.ReportNavigationRow(null, null));

        var report = new ReportService(repository).detail("daily", "2026-12-12").orElseThrow();
        var entries = report.sections().getFirst().items();
        assertThat(entries).extracting(ReportService.ReportEntry::storySlug)
                .containsExactly(null, null, null, null, "public-story");
        assertThat(entries).extracting(ReportService.ReportEntry::canonicalUrl)
                .containsExactly("https://example.com/0", "https://example.com/1",
                        "https://example.com/2", "https://example.com/3", "https://example.com/4");
        assertThat(report.stats()).isEqualTo(new ReportService.ReportStats(5, 1, 3, 2, 4, 1));
    }

    private static ReportRepository.ReportEntryRow row(
            int position, String source, UUID group, String slug) {
        return new ReportRepository.ReportEntryRow(
                "research", position, UUID.randomUUID(), "标题", "摘要",
                "https://example.com/" + position, "research", source, source, source,
                source.equals("a") ? "primary" : "community", group, slug, group == null ? 1 : 2);
    }

    private static ReportService.ReportEntry entry(
            String section, String suffix, String source, String tier, String story) {
        return new ReportService.ReportEntry(
                section,
                0,
                UUID.nameUUIDFromBytes(suffix.getBytes(StandardCharsets.UTF_8)),
                "标题 " + suffix,
                "摘要",
                "https://example.com/" + suffix,
                section,
                source,
                source,
                source,
                tier,
                story,
                story == null ? 1 : 2);
    }
}
