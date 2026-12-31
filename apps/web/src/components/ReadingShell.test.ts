import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

import { EventsBoard, HeatBoard, TopicsBoard } from "./Boards";
import { PageHead } from "./ReadingShell";
import { Sidebar } from "./Sidebar";
import { CategoryTabs } from "./CategoryTabs";
import { readingExport } from "./ReadingTools";

const query = vi.hoisted(() => new URLSearchParams());
vi.mock("next/navigation", () => ({
  useSearchParams: () => query,
  usePathname: () => "/vendors/lab",
  useRouter: () => ({}),
}));

describe("shared reading views", () => {
  it("exports just portable article and topic fields", () => {
    const saved = [{ title: "示例", href: "/items/a", extra: "omit" }];
    const topics = [{ title: "实验室", href: "/vendors/lab" }];
    expect(JSON.parse(readingExport({ saved, topics }))).toEqual({
      version: 1, saved: [{ title: "示例", href: "/items/a" }], topics,
    });
  });

  it("reads a shared category and recovers gracefully if the category disappears", () => {
    const page = () => renderToStaticMarkup(createElement(HeatBoard, {
      items: ["甲", "乙"].map(id => ({
        id, title: id, heat: 4, independentSources: 1, sourceName: "研究所", contentType: id,
      })),
    }));
    try {
      query.set("view", "乙");
      expect(page()).not.toContain('href="/items/甲"');
      expect(page()).toContain('href="/items/乙"');
      query.set("view", "失效");
      expect(page()).toContain('href="/items/甲"');
    } finally {
      query.delete("view");
    }
  });

  it("highlights only the topic map when reading a vendor", () => {
    const links = renderToStaticMarkup(createElement(Sidebar)).match(/<a [^>]*aria-current="page"[^>]*>/g);
    expect(links).toHaveLength(1);
    expect(links![0]).toContain('href="/topics"');
  });

  it("labels totals separately from the currently filtered result count", () => {
    const html = renderToStaticMarkup(createElement(CategoryTabs, {
      tabs: [{ key: "model", label: "模型", total: 29 }],
      params: { q: "demo" }, active: "model", basePath: "/items",
    }));
    expect(html).toContain('aria-label="模型，全站 29 条"');
    expect(html).toContain('href="/items?q=demo&amp;category=model"');
  });

  it("preserves the active category and safely escapes the current search", () => {
    const html = renderToStaticMarkup(createElement(PageHead, {
      title: "全部动态", description: "", category: "research", query: "A&B",
    }));
    expect(html).toContain('action="/items"');
    expect(html).toContain('name="category" value="research"');
    expect(html).toContain('value="A&amp;B"');
  });

  it("keeps operations read-only and links to content search", () => {
    const html = renderToStaticMarkup(createElement(PageHead, {
      title: "运维状态", description: "", readOnly: true,
    }));
    expect(html).not.toContain("<form");
    expect(html).toContain('href="/items#content-search"');
  });

  it("preserves ranking on ties and renders relative heat without extra trend data", () => {
    const items = ["b", "a", "c"].map((id, i) => ({
      id, title: id, heat: i < 2 ? 10 : 5, independentSources: 1, sourceName: "研究所",
    }));
    const html = renderToStaticMarkup(createElement(HeatBoard, { items }));
    expect(html.match(/href="\/items\/\w"/g)).toEqual([
      'href="/items/b"', 'href="/items/a"', 'href="/items/c"',
    ]);
    expect(html).toContain("width:50%");
    expect(html).not.toContain("涨幅");
  });

  it("uses stable story links and displays independent source counts separately", () => {
    const html = renderToStaticMarkup(createElement(EventsBoard, { stories: [{
      id: "42", slug: "stable-name", title: "更新", independentSources: 2,
      itemCount: 4, locked: false, sourceNames: ["甲", "乙"],
    }] }));
    expect(html).toContain('href="/stories/stable-name"');
    expect(html).toContain("4 篇报道 · 2 家独立信源");
    expect(html).toContain('aria-pressed="true"');
    expect(html).toContain('href="/ask?');
  });

  it("distinguishes vendor metrics from general topics, including zero recent items", () => {
    const html = renderToStaticMarkup(createElement(TopicsBoard, { sections: [{
      name: "主题", cards: [
        { slug: "demo", name: "示例", total: 7, href: "/topics/demo" },
        { slug: "lab", name: "实验室", total: 5, href: "/vendors/lab",
          recentPrimaryTotal: 0, relatedTotal: 1, mentionTotal: 4 },
      ],
    }] }));
    expect(html).toContain('href="/topics/demo"');
    expect(html).toContain('href="/vendors/lab"');
    expect(html).toContain("查看 7 条内容");
    expect(html).toContain("近 7 天 0 条核心动态");
    expect(html).toContain("查看 5 条核心动态");
  });
});
