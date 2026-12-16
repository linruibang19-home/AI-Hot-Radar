import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fetchOperationsOverview } from "./overview-api";

const asOf = "2026-12-11T07:00:00Z";
const snapshot = {
  asOf,
  crawl: { succeeded: 0, failed: 0, latestCompletedAt: null },
  dailyReport: null,
  rag: null,
};

let sequence = 0;
beforeEach(() => vi.stubEnv("AHR_ADMIN_VIEWER_TOKEN", `viewer-example-${++sequence}`));
afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
});

describe("operations overview API", () => {
  it("uses only the last good snapshot on a transient failure and clears it on access denial", async () => {
    const now = vi.spyOn(Date, "now").mockReturnValue(0);
    vi.stubGlobal("fetch", vi.fn()
      .mockResolvedValueOnce(Response.json(snapshot))
      .mockRejectedValueOnce(new DOMException("timeout", "TimeoutError"))
      .mockResolvedValueOnce(new Response(null, { status: 403 }))
      .mockResolvedValueOnce(new Response(null, { status: 503 })));
    expect(await fetchOperationsOverview()).toEqual({ state: "ready", snapshot });
    now.mockReturnValue(30_001);
    expect(await fetchOperationsOverview()).toEqual({ state: "stale", snapshot });
    now.mockReturnValue(35_002);
    expect(await fetchOperationsOverview()).toEqual({ state: "unavailable" });
    now.mockReturnValue(40_003);
    expect(await fetchOperationsOverview()).toEqual({ state: "unavailable" });
  });

  it("avoids the admin request when the server viewer credential is missing", async () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);

    vi.stubEnv("AHR_ADMIN_VIEWER_TOKEN", "");
    expect(await fetchOperationsOverview()).toEqual({ state: "unavailable" });
    expect(fetch).not.toHaveBeenCalled();
  });

  it("uses the server viewer credential only for a fixed read on Core", async () => {
    const fetch = vi.fn().mockResolvedValue(Response.json(snapshot));
    vi.stubGlobal("fetch", fetch);

    expect(await fetchOperationsOverview()).toEqual({ state: "ready", snapshot });
    expect(fetch).toHaveBeenCalledWith(
      expect.stringMatching(/\/api\/v1\/admin\/operations\/overview$/),
      expect.objectContaining({
        headers: { Authorization: `Bearer viewer-example-${sequence}` },
        cache: "no-store",
        redirect: "error",
        signal: expect.any(AbortSignal),
      }),
    );
    expect(fetch.mock.calls[0][1]).not.toHaveProperty("body");
  });

  it.each([401, 403, 503])("returns an unavailable snapshot for upstream HTTP %i", async (status) => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(null, { status })));
    expect(await fetchOperationsOverview()).toEqual({ state: "unavailable" });
  });

  it("treats a timeout as a failed read", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new DOMException("timed out", "TimeoutError")));
    expect(await fetchOperationsOverview()).toEqual({ state: "unavailable" });
  });

  it.each([
    { ...snapshot, crawl: { succeeded: -1, failed: 1, latestCompletedAt: asOf } },
    { ...snapshot, dailyReport: { periodKey: "../admin", publishedAt: null } },
    { ...snapshot, rag: { status: "constructor", model: "model", completedAt: asOf, cacheReplay: false } },
    { ...snapshot, asOf: "2026-12-11T07:00:00" },
    { ...snapshot, backup: { backupAt: null, checksumStatus: "PASSED" } },
    { ...snapshot, backup: { backupAt: "/backups/internal.dump", checksumStatus: "FAILED" } },
  ])("rejects malformed snapshots", async (payload) => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json(payload)));
    expect(await fetchOperationsOverview()).toEqual({ state: "unavailable" });
  });

  it("shares simultaneous reads and refreshes the snapshot at the cache boundary", async () => {
    const now = vi.spyOn(Date, "now").mockReturnValue(0);
    const fetch = vi.fn().mockResolvedValueOnce(Response.json(snapshot))
      .mockResolvedValueOnce(Response.json({ ...snapshot, asOf: "2026-12-11T07:00:30Z" }));
    vi.stubGlobal("fetch", fetch);
    const results = await Promise.all([fetchOperationsOverview(), fetchOperationsOverview()]);
    expect(results).toEqual([{ state: "ready", snapshot }, { state: "ready", snapshot }]);
    now.mockReturnValue(29_999);
    await fetchOperationsOverview();
    expect(fetch).toHaveBeenCalledTimes(1);
    now.mockReturnValue(30_000);
    await fetchOperationsOverview();
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it("retries a failed read after a short delay", async () => {
    const now = vi.spyOn(Date, "now").mockReturnValue(0);
    const fetch = vi.fn().mockResolvedValueOnce(new Response(null, { status: 503 }))
      .mockResolvedValueOnce(Response.json(snapshot));
    vi.stubGlobal("fetch", fetch);
    expect(await fetchOperationsOverview()).toEqual({ state: "unavailable" });
    now.mockReturnValue(4_999);
    await fetchOperationsOverview();
    expect(fetch).toHaveBeenCalledTimes(1);
    now.mockReturnValue(5_000);
    expect(await fetchOperationsOverview()).toEqual({ state: "ready", snapshot });
  });
});
