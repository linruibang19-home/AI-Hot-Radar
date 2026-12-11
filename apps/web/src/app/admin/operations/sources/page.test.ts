import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { SourceObservation } from "@/features/operations/source-operations-api";
import SourceOperationsPage from "./page";

const asOf = "2026-12-11T04:15:00Z";
const base: SourceObservation = {
  id: "active", name: "正常信源样本", organization: "示例", priority: "P0", profile: "docs_changelog",
  runtimeState: "ACTIVE", configuredEnabled: true, operatorEnabled: null, effectiveEnabled: true,
  lastSuccessAt: asOf,
  latestRun: { finishedAt: asOf, status: "SUCCESS", discovered: 0, persisted: 0, accepted: 0, rejected: 0,
    httpStatus: 304, errorCode: null },
  fulltext24h: { accepted: 0, metadataOnly: 0, rejected: 0 },
};
const sources: SourceObservation[] = [
  base,
  {
    ...base, id: "failed", name: "轮询失败样本", runtimeState: "RATE_LIMITED",
    latestRun: { ...base.latestRun!, status: "FAILED", httpStatus: 429, errorCode: "HTTP_429" },
  },
  {
    ...base, id: "metadata", name: "仅元数据样本", runtimeState: "METADATA_ONLY", latestRun: null,
    fulltext24h: { accepted: 0, metadataOnly: 3, rejected: 1 },
  },
  {
    ...base, id: "paused", name: "运维暂停样本", operatorEnabled: false, effectiveEnabled: false,
  },
];

function mockSnapshot(rows: SourceObservation[] = sources) {
  const fetch = vi.fn().mockResolvedValue(Response.json({ asOf, sources: rows }));
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

async function render(view?: string | string[]) {
  return renderToStaticMarkup(await SourceOperationsPage({ searchParams: Promise.resolve({ view }) }));
}

let sequence = 0;
beforeEach(() => vi.stubEnv("AHR_ADMIN_VIEWER_TOKEN", `viewer-example-${++sequence}`));
afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

describe("信源健康", () => {
  it("shows failed polls, missing polls and metadata decisions in the default view", async () => {
    const fetch = mockSnapshot();
    const html = await render();
    expect(html).toContain('href="?view=attention" aria-current="page"');
    expect(html).toContain("轮询失败");
    expect(html).not.toContain("HTTP_429");
    expect(html).toContain("暂无调度记录");
    expect(html).toContain("<dt>仅元数据</dt><dd>3</dd>");
    expect(html).toContain("<dt>拒绝</dt><dd>1</dd>");
    expect(html).not.toMatch(/无新内容|入库或更新|运维暂停样本/);
    expect(fetch).toHaveBeenCalledWith(expect.stringMatching(/\/operations\/sources$/),
      expect.objectContaining({ headers: { Authorization: "Bearer viewer-example-1" }, cache: "no-store" }));
    expect(html).not.toContain("viewer-example");
  });

  it("shows 304 as an uneventful poll and distinguishes persistence from accepted bodies", async () => {
    mockSnapshot([
      base,
      { ...base, id: "persisted", latestRun: { ...base.latestRun!, httpStatus: 200, discovered: 4,
        accepted: 3, rejected: 1, persisted: 2 } },
    ]);
    const html = await render("all");
    expect(html).toContain("无新内容");
    expect(html).not.toContain("HTTP 304");
    expect(html).toContain("本轮有正文被拒");
    expect(html).toContain("<dt>正文通过</dt><dd>3</dd>");
    expect(html).toContain("<dt>入库或更新</dt><dd>2</dd>");
  });

  it("filters by effective config even when the recorded runtime is active", async () => {
    mockSnapshot();
    const html = await render("paused");
    expect(html).toContain('href="?view=paused" aria-current="page"');
    expect(html).toContain("运维暂停样本");
    expect(html).toContain("已暂停");
    expect(html).not.toContain("登记配置");
    expect(html).not.toContain("运维覆盖");
    expect(html).not.toContain("正常信源样本");
  });

  it("distinguishes an empty registry from a valid empty attention filter", async () => {
    mockSnapshot([]);
    expect(await render()).toContain("暂无登记信源");
    vi.stubEnv("AHR_ADMIN_VIEWER_TOKEN", "viewer-example-new-snapshot");
    mockSnapshot([base]);
    expect(await render(["unknown", "all"])).toContain("暂无需关注的信源");
  });

  it.each([401, 503])(
    "shows read unavailability for HTTP %s", async (status) => {
      vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(null, { status })));
      const html = await render();
      expect(html).toContain("暂时无法读取信源数据");
      expect(html).not.toContain("暂无登记信源");
    },
  );

  it("does not substitute zero counts for a malformed snapshot", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json({ asOf, sources: [{ ...base, fulltext24h: {} }] })));
    expect(await render()).toContain("暂时无法读取信源数据");
  });
});
