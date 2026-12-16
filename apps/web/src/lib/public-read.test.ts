import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import Hot from "@/app/hot/page";
import Item from "@/app/items/[id]/page";
import Saved, { generateMetadata } from "@/app/ask/[id]/page";
import { GET as ask } from "@/app/api/ask/route";
import { GET as saved } from "@/app/api/ask/[id]/route";
import { GET as feed } from "@/app/api/items/route";
import { fetchHot, fetchItem, fetchItems, fetchStats, fetchReport, fetchStory, fetchTopicFeed, fetchVendorFeed } from "./api";
import { loadSavedAnswer } from "./saved-answer";
import { readJson } from "./public-read";

const params = Promise.resolve({ id: "fixture" });
const secret = "PRIVATE_BACKEND_ERROR /backups/private.dump viewer-secret";
const failure = (status: number) => () => Promise.resolve(new Response(secret, { status }));
const get = (url: string) => new Request("https://test.invalid" + url);

afterEach(() => vi.unstubAllGlobals());

describe("public read boundaries", () => {
  it("keeps valid content, linked feeds, and real zero counts intact", async () => {
    const item = { id: "a", title: "原文", source: { id: "org", name: "发布方" } };
    const page = { hasMore: false, nextCursor: null };
    const linked = { data: [{ item }], total: 1, page };
    const stats = { items: 0, enriched: 0, chunks: 0, activeSources: 0 };
    const report = { bodyMarkdown: "日报", sections: [{ items: [] }], navigation: {}, stats: {} };
    const story = { story: { title: "事件", sourceNames: [] }, timeline: [] };
    vi.stubGlobal("fetch", vi.fn()
      .mockResolvedValueOnce(Response.json({ page, data: [] }))
      .mockResolvedValueOnce(Response.json(stats))
      .mockResolvedValueOnce(Response.json(item))
      .mockResolvedValueOnce(Response.json(linked))
      .mockResolvedValueOnce(Response.json(linked))
      .mockResolvedValueOnce(Response.json(story))
      .mockResolvedValueOnce(Response.json(report)));
    expect(await fetchItems()).toEqual({ page, data: [] });
    expect(await fetchStats()).toEqual(stats);
    expect(await fetchItem("a")).toEqual(item);
    expect(await fetchTopicFeed("topic")).toEqual(linked);
    expect(await fetchVendorFeed("vendor")).toEqual(linked);
    expect(await fetchStory("story")).toEqual(story);
    expect(await fetchReport("daily", "2026-12-13")).toEqual(report);
  });

  it("returns citations, dates and cache lineage without internal diagnostics", async () => {
    const turn = {
      answerMarkdown: "回答", question: "问题", refused: false, limitations: [], considered: [],
      citations: [{ title: "来源", excerpt: "原文", number: 1, url: "https://test.invalid/item", path: secret }],
      trace: [{ title: "来源", boosts: [], fingerprint: secret }],
      metrics: { cache: { replayOf: "origin", outcome: "exact", fingerprint: secret }, key: secret },
      plan: { time_range: { calendar: { from: "2026-12-16", to: "2026-12-16", token: secret } } },
      token: secret,
    };
    vi.stubGlobal("fetch", vi.fn()
      .mockResolvedValueOnce(Response.json(turn))
      .mockResolvedValueOnce(Response.json({ turns: [turn], path: secret }))
      .mockResolvedValueOnce(Response.json({ conversations: [turn], apiKey: secret })));
    const responses = [await loadSavedAnswer("fixture"),
      await (await ask(get("/api/ask?conversation=fixture"))).json(),
      await (await ask(get("/api/ask"))).json()];
    for (const response of responses) {
      const text = JSON.stringify(response);
      expect(text).toContain("原文");
      expect(text).toContain("2026-12-16");
      expect(text).toContain('"replayOf":"origin"');
      expect(text).not.toMatch(/PRIVATE_BACKEND_ERROR|fingerprint|viewer-secret|private.dump/);
    }
  });

  it("shows a genuine empty list without exposing operational commands", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Response.json([])));
    const html = renderToStaticMarkup(await Hot());
    expect(html).toContain("暂时没有上榜内容");
    expect(html).not.toMatch(/docker|重新读取/);
  });

  it("does not convert 404s on collections or server failures into empty data", async () => {
    vi.stubGlobal("fetch", vi.fn(failure(404)));
    await expect(fetchHot()).rejects.toMatchObject({ kind: "unavailable" });
    await expect(fetchItem("fixture")).resolves.toBeNull();
    await expect(loadSavedAnswer("fixture")).resolves.toBeNull();
    for (const page of [Item, Saved]) {
      await expect(page({ params })).rejects.toMatchObject({ digest: expect.stringContaining("404") });
    }
    vi.stubGlobal("fetch", vi.fn(failure(503)));
    await expect(fetchStats()).rejects.toMatchObject({ kind: "unavailable" });
    await expect(fetchItems()).rejects.toMatchObject({ kind: "unavailable" });
    expect(await generateMetadata({ params })).toMatchObject({ title: "RAG 问答记录" });
    for (const element of [await Hot(), await Item({ params }), await Saved({ params })]) {
      const html = renderToStaticMarkup(element);
      expect(html).toContain("暂时无法读取内容");
      expect(html).toContain("重新读取");
      expect(html).not.toMatch(/PRIVATE_BACKEND_ERROR|private.dump|viewer-secret|0 条|上榜内容|不存在/);
    }
  });

  it("bounds reads and distinguishes a timeout from missing data", async () => {
    const upstream = vi.fn(async () => { throw new DOMException(secret, "TimeoutError"); });
    vi.stubGlobal("fetch", upstream);
    expect(renderToStaticMarkup(await Saved({ params }))).toContain("读取超时");
    expect(upstream).toHaveBeenCalledWith(expect.any(String), expect.objectContaining({
      signal: expect.any(AbortSignal), cache: "no-store",
    }));
    await expect(readJson("/api/items", Array.isArray)).rejects.toMatchObject({ kind: "timeout" });
  });

  it.each([null, {}, { error: secret }, { data: [], page: { hasMore: true } }])(
    "rejects a malformed success without fabricating article or history data", async (body) => {
      vi.stubGlobal("fetch", vi.fn(async () => Response.json(body)));
      await expect(fetchItems()).rejects.toMatchObject({ kind: "unavailable" });
      await expect(fetchHot()).rejects.toMatchObject({ kind: "unavailable" });
      await expect(loadSavedAnswer("fixture")).rejects.toMatchObject({ kind: "unavailable" });
      expect((await ask(get("/api/ask?threads=1"))).status).toBe(502);
    },
  );

  it.each([[500, 502], [503, 502], [408, 504], [504, 504]])(
    "relays upstream %i as a safe status %i across public proxies", async (status, expected) => {
      vi.stubGlobal("fetch", vi.fn(failure(status)));
      for (const response of [
        await ask(get("/api/ask")), await ask(get("/api/ask?threads=1")),
        await ask(get("/api/ask?conversation=fixture")),
        await saved(get("/api/ask/fixture"), { params }), await feed(get("/api/items?day=2026-12-13")),
      ]) {
        expect(response.status).toBe(expected);
        expect(response.headers.get("cache-control")).toBe("no-store");
        expect(await response.json()).toEqual({ error: expected === 504 ? "timeout" : "unavailable" });
      }
    },
  );

  it("allows an empty successful history and a subsequent read after failure", async () => {
    const request = get("/api/ask?threads=1");
    const example = { conversationId: "fixture", title: "问题", turns: 2, lastAskedAt: null };
    vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(Response.json({ threads: [] }))
      .mockResolvedValueOnce(new Response(secret, { status: 503 }))
      .mockResolvedValueOnce(Response.json({ threads: [example] })));
    expect(await (await ask(request)).json()).toEqual({ threads: [] });
    expect((await ask(request)).status).toBe(502);
    expect(await (await ask(request)).json()).toEqual({ threads: [example] });
  });
});
