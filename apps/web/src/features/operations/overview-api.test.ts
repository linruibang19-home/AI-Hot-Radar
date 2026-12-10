import { afterEach, describe, expect, it, vi } from "vitest";
import { fetchOperationsOverview } from "./overview-api";

const asOf = "2026-12-11T07:00:00Z";
const snapshot = {
  asOf,
  crawl: { succeeded: 0, failed: 0, latestCompletedAt: null },
  dailyReport: null,
  rag: null,
};

afterEach(() => vi.unstubAllGlobals());

describe("operations overview API", () => {
  it("never substitutes the Web service credential for an unauthenticated visitor", async () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);

    for (const authorization of [null, "Basic test", "Bearer "]) {
      expect(await fetchOperationsOverview(authorization)).toEqual({ state: "forbidden" });
    }
    expect(fetch).not.toHaveBeenCalled();
  });

  it("forwards the caller credential only to Core and accepts a valid empty snapshot", async () => {
    const fetch = vi.fn().mockResolvedValue(Response.json(snapshot));
    vi.stubGlobal("fetch", fetch);

    expect(await fetchOperationsOverview("Bearer viewer-example")).toEqual({ state: "ready", snapshot });
    expect(fetch).toHaveBeenCalledWith(
      expect.stringMatching(/\/api\/v1\/admin\/operations\/overview$/),
      expect.objectContaining({
        headers: { Authorization: "Bearer viewer-example" },
        cache: "no-store",
        redirect: "error",
        signal: expect.any(AbortSignal),
      }),
    );
  });

  it.each([401, 403, 503])("distinguishes failed authorization from failed reads (%i)", async (status) => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(null, { status })));
    expect(await fetchOperationsOverview("Bearer viewer-example")).toEqual({
      state: status === 503 ? "unavailable" : "forbidden",
    });
  });

  it("treats a timeout as a failed read", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new DOMException("timed out", "TimeoutError")));
    expect(await fetchOperationsOverview("Bearer viewer-example")).toEqual({ state: "unavailable" });
  });

  it.each([
    { ...snapshot, crawl: { succeeded: -1, failed: 1, latestCompletedAt: asOf } },
    { ...snapshot, dailyReport: { periodKey: "../admin", publishedAt: null } },
    { ...snapshot, rag: { status: "constructor", model: "model", completedAt: asOf, cacheReplay: false } },
    { ...snapshot, asOf: "2026-12-11T07:00:00" },
  ])("rejects malformed snapshots", async (payload) => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json(payload)));
    expect(await fetchOperationsOverview("Bearer viewer-example")).toEqual({ state: "unavailable" });
  });
});
