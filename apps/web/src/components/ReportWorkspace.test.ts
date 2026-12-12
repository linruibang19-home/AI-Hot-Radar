import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { ReportWorkspace } from "./ReportWorkspace";
import type { ReportDetail, ReportPeriod } from "@/lib/api";

const SOURCE = readFileSync(
  fileURLToPath(new URL("./ReportWorkspace.tsx", import.meta.url)),
  "utf8",
);

describe("report workspace", () => {
  it("keeps daily, weekly, and monthly in one archive reader", () => {
    expect(SOURCE).toContain("REPORT_PERIODS.map");
    expect(SOURCE).toContain('aria-label="报告档案"');
    expect(SOURCE).toContain('aria-current={current ? "page" : undefined}');
  });

  it("renders the structured read model instead of generated markdown", () => {
    expect(SOURCE).toContain("report.sections.map");
    expect(SOURCE).toContain("section.items.map");
    expect(SOURCE).not.toContain("bodyMarkdown");
    expect(SOURCE).not.toContain("dangerouslySetInnerHTML");
  });

  it.each<[ReportPeriod, string]>([
    ["daily", "2026-12-12"],
    ["weekly", "2026-W50"],
    ["monthly", "2026-12"],
  ])("only links public timelines in %s and keeps every original", (period, date) => {
    const items = [null, null, "public-event"].map((storySlug, position) => ({
      id: String(position), position, section: "research", title: `条目 ${position}`,
      sourceId: "source", sourceName: "来源", sourceTier: "primary",
      canonicalUrl: `https://example.com/${position}`, storySlug,
      // A multi-source group can still fall below the confidence threshold.
      independentSources: position === 0 ? 1 : 2,
    }));
    const report: ReportDetail = {
      date, title: "报告", summary: "摘要", status: "PUBLISHED", bodyMarkdown: "",
      generatedAt: "2026-12-12T12:00:00Z", itemCount: items.length, navigation: {},
      sections: [{ key: "research", label: "研究", count: items.length, items }],
      stats: { items: 3, sections: 1, sources: 1, primarySources: 3, stories: 3, readingMinutes: 1 },
    };
    const html = renderToStaticMarkup(createElement(ReportWorkspace, { period, reports: [report], report }));
    expect(html.match(/href="\/stories\/[^"]*"/g)).toEqual(['href="/stories/public-event"']);
    for (const item of items) {
      expect(html).toContain(`href="${item.canonicalUrl}"`);
    }
    expect(html.match(/阅读原文/g)).toHaveLength(items.length);
  });

  it("keeps every fact traceable to its original evidence", () => {
    expect(SOURCE).toContain('href={entry.canonicalUrl}');
    expect(SOURCE).toContain("阅读原文 ↗");
    expect(SOURCE).toContain("查看事件脉络");
    expect(SOURCE).toContain("entry.sourceName");
  });

  it("makes draft state and AI disclosure visible", () => {
    expect(SOURCE).toContain("report.status");
    expect(SOURCE).toContain("DRAFT 预览");
    expect(SOURCE).toContain("事实以原文为准");
  });

  it("adds email delivery without turning the report reader client-only", () => {
    expect(SOURCE).toContain("<ReportSubscribe period={period} />");
    expect(SOURCE).not.toContain('"use client"');
  });
});
