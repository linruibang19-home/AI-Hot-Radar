import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { SourceObservation } from "@/features/operations/source-operations-api";
import { revalidatePath } from "next/cache";
import { retrySourceSnapshot } from "./actions";
import SourceOperationsPage from "./page";

vi.mock("next/cache", () => ({ revalidatePath: vi.fn() }));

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
  vi.useRealTimers();
  vi.clearAllMocks();
});

describe("信源健康", () => {
  it("shows failed polls, missing polls and metadata decisions in the default view", async () => {
    const fetch = mockSnapshot();
    const html = await render();
    expect(html).toContain('href="?view=attention" aria-current="page"');
    expect(html).toContain("轮询失败");
    expect(html).toContain("2 个信源需关注");
    expect(html).toContain("正常 1 · 需关注 2 · 已暂停 1");
    expect(html).toContain('data-tone="warning" style="flex-grow:2"');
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
      expect(html).toContain("暂无可用快照");
      expect(html).toContain(">重试</button>");
      expect(html).not.toContain("暂无登记信源");
    },
  );

  it("retains the last successful snapshot and its time when a later read times out", async () => {
    vi.useFakeTimers({ now: new Date(asOf) });
    const fetch = mockSnapshot();
    expect(await render("all")).toContain("数据读取于");
    vi.advanceTimersByTime(30_001);
    fetch.mockRejectedValueOnce(new DOMException("Fixture timeout", "TimeoutError"));

    const html = await render("paused");
    expect(html).toContain("显示上次成功快照");
    expect(html).not.toContain("启用信源轮询正常");
    expect(html).toContain(`dateTime="${asOf}"`);
    expect(html).toContain("运维暂停样本");
    expect(html).toContain(">重试</button>");
    expect(html).not.toContain("数据读取于");
    expect(html).not.toContain("Fixture timeout");
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it("retries after the failure cooldown, coalescing requests and preserving the selected filter", async () => {
    vi.useFakeTimers({ now: new Date(asOf) });
    const fetch = mockSnapshot();
    await render("paused");
    vi.advanceTimersByTime(30_001);
    fetch.mockResolvedValueOnce(new Response(null, { status: 503 }));
    expect(await render("paused")).toContain("显示上次成功快照");

    const recoveredAt = "2026-12-11T04:16:00Z";
    const paused = { ...base, id: "recovered", name: "已更新的暂停信源", effectiveEnabled: false };
    fetch.mockResolvedValueOnce(Response.json({ asOf: recoveredAt, sources: [paused] }));
    const retries = [retrySourceSnapshot(), retrySourceSnapshot()];
    await vi.advanceTimersByTimeAsync(4_999);
    expect(fetch).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(1);
    await Promise.all(retries);

    const html = await render("paused");
    expect(html).toContain("数据读取于");
    expect(html).toContain(`dateTime="${recoveredAt}"`);
    expect(html).toContain("已更新的暂停信源");
    expect(html).toContain('href="?view=paused" aria-current="page"');
    expect(html).not.toContain("上次成功快照");
    expect(fetch).toHaveBeenCalledTimes(3);
    expect(revalidatePath).toHaveBeenCalledWith("/admin/operations/sources");
  });

  it.each([302, 403])("discards the previous snapshot for HTTP %s", async (status) => {
    vi.useFakeTimers({ now: new Date(asOf) });
    const fetch = mockSnapshot();
    await render("all");
    vi.advanceTimersByTime(30_001);
    fetch.mockResolvedValueOnce(new Response(null, { status }));
    const html = await render("all");
    expect(html).toContain("暂无可用快照");
    expect(html).not.toContain("正常信源样本");
    expect(html).not.toContain("上次成功快照");
  });

  it("does not substitute zero counts for a malformed snapshot", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json({ asOf, sources: [{ ...base, fulltext24h: {} }] })));
    expect(await render()).toContain("暂时无法读取信源数据");
  });
});
