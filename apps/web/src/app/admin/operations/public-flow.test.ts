import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, expect, it, vi } from "vitest";
import OperationsOverviewPage from "./page";
import RagAcceptancePage from "./quality/page";
import ModelOperationsPage from "./models/page";
import SourceOperationsPage from "./sources/page";
import LegacySourcesPage from "../sources/page";

vi.mock("next/headers", () => ({
  headers: () => { throw new Error("Public pages must not read caller credentials"); },
  cookies: () => { throw new Error("Public pages must not require a session"); },
}));

const asOf = "2026-12-11T07:00:00Z";
const snapshots: Record<string, object> = {
  overview: { asOf, crawl: { succeeded: 1, failed: 0, latestCompletedAt: asOf }, dailyReport: null, rag: null },
  "rag-profile": { release: null, generator: null, generationConfig: null, prompt: null, retrieval: null },
  models: {
    asOf, windowDays: 30, primaryModel: "Fixture generator", standbyModel: null, standbyDailyLimit: null,
    generated: null, cached: null, latency: { samples: 0, p50Ms: null, p95Ms: null, minimumSamples: 20, sloP95Ms: 30000 },
  },
  sources: { asOf, sources: [] },
};

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

it("renders and links all four read-only views for a visitor", async () => {
  const viewer = "fixture-server-viewer-credential";
  vi.stubEnv("AHR_ADMIN_VIEWER_TOKEN", viewer);
  vi.stubGlobal("fetch", vi.fn(async (url: string) => Response.json(snapshots[url.split("/").at(-1) ?? ""])));
  const routes = [
    ["", "production-links", OperationsOverviewPage],
    ["/quality", "current-acceptance", RagAcceptancePage],
    ["/models", "model-configuration", ModelOperationsPage],
    ["/sources", "source-observations",
      () => SourceOperationsPage({ searchParams: Promise.resolve({}) })],
  ] as const;
  for (const [path, marker, page] of routes) {
    const html = renderToStaticMarkup(await page());
    expect(html).toContain(`id="${marker}"`);
    const main = html.match(/<nav [^>]*aria-label="运维状态".*?<\/nav>/)?.[0] ?? "";
    expect(main.match(/<a /g)).toHaveLength(3);
    for (const destination of ["", "/sources", "/models"]) {
      expect(main).toContain(`href="/admin/operations${destination}"`);
    }
    const inQA = path === "/models" || path === "/quality";
    const current = main.match(/<a [^>]*aria-current="(?:true|page)"[^>]*>([^<]+)<\/a>/)?.[1];
    expect(current).toBe(inQA ? "问答" : path === "/sources" ? "采集" : "概览");
    expect(html.includes('aria-label="问答视图"')).toBe(inQA);
    if (inQA) {
      expect(html).toContain('href="/admin/operations/quality"');
      expect(html).toMatch(new RegExp(`<a [^>]*aria-current="page"[^>]*>${path === "/quality" ? "质量验收" : "运行"}</a>`));
    }
    expect(html).not.toMatch(/<form|type="password"|\/api\/v1\/admin\/|运维访问密钥/);
    expect(html).not.toContain(viewer);
  }
});

it("keeps the legacy source entry linked to the workbench", () => {
  expect(LegacySourcesPage).toThrow(expect.objectContaining({
    digest: expect.stringContaining("/admin/operations/sources"),
  }));
});
