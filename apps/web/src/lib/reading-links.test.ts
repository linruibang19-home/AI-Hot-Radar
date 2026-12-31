import { describe, expect, it } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { publisherUrl, ReadingData, readingMetadata } from "./reading-meta";
import { feedPath, feedReturn, followUpDraft, followUpHref } from "./reading-links";
import { generateMetadata as indexMeta } from "@/app/page";
import { generateMetadata as itemsMeta } from "@/app/items/page";
import { generateMetadata as editionMeta } from "@/app/reports/[period]/[key]/page";
import { generateMetadata as reportsMeta } from "@/app/reports/page";

describe("reading context", () => {
  it("round-trips titles without introducing a second query parameter", () => {
    const url = new URL(followUpHref("  SVG & PNG?  图层 #1\n示例  "), "https://reading.test");
    expect(url.pathname).toBe("/ask");
    expect([...url.searchParams.keys()]).toEqual(["topic"]);
    expect(followUpDraft(url.search)).toBe("关于「SVG & PNG? 图层 #1 示例」，原文确认了哪些关键信息？");
    expect(followUpDraft("?topic=" + "🔍".repeat(350)).length).toBeLessThanOrEqual(300);
    expect(followUpDraft("?topic=%20")).toBe("");
  });

  it("retains only supported internal feed filters", () => {
    const day = "/items?day=2026-12-31&source=demo.channel";
    expect(feedReturn(day)?.href).toBe(day);
    expect(feedReturn("/items?day=oops&source=//other.test")?.href).toBe("/items");
    expect(feedReturn("/?day=2026-12-31")?.href).toBe("/");
    const path = feedPath("/items", { q: "AI + AI", category: "research" });
    expect(feedReturn(path + "&next=other")?.href).toBe(path);
    expect(feedReturn("/?sort=heat")).toEqual({ href: "/?sort=heat", label: "返回精选" });
    for (const link of ["//other.test", "https://other.test", "/items/../ask", "/ask"]) {
      expect(feedReturn(link)).toBeNull();
    }
  });

  it("keeps filters out of canonical and search indexes", async () => {
    expect(await itemsMeta({ searchParams: Promise.resolve({ day: "2026-12-31" }) }))
      .toMatchObject({ robots: { index: false } });
    const searchParams = Promise.resolve({ category: "research", q: "模型" });
    expect(await indexMeta({ searchParams })).toMatchObject({ alternates: { canonical: "/" }, robots: { index: false } });
    expect(await itemsMeta({ searchParams })).toMatchObject({ alternates: { canonical: "/items" }, robots: { index: false } });
    expect(await itemsMeta({ searchParams: Promise.resolve({}) })).toMatchObject({ robots: { index: true } });
  });

  it("keeps period archives distinct from individual reports", async () => {
    const archive = await reportsMeta({ searchParams: Promise.resolve({ period: "weekly" }) });
    expect(archive.alternates?.canonical).toBe("/reports?period=weekly");
    const meta = await editionMeta({ params: Promise.resolve({ period: "weekly", key: "2026-W51" }) });
    expect(meta.alternates?.canonical).toBe("/reports/weekly/2026-W51");
    expect(meta.openGraph?.url).toBe(meta.alternates?.canonical);
  });

  it("credits the publisher and escapes untrusted article names in structured data", () => {
    const url = publisherUrl("https://original.test/doc/1");
    expect(readingMetadata("出处", url).alternates?.canonical).toBe(url);
    expect(publisherUrl("javascript:void(0)")).toBeUndefined();
    expect(readingMetadata("无原文").robots).toMatchObject({ index: false });
    const title = "</script><script>incorrect</script>";
    const html = renderToStaticMarkup(createElement(ReadingData, { type: "Article", title, url }));
    expect(html.match(/<script/g)).toHaveLength(1);
    expect(JSON.parse(html.slice(html.indexOf(">") + 1, -9))).toMatchObject({ name: title, url });
  });
});
