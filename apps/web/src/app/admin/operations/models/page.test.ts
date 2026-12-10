import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import ModelOperationsPage from "./page";

vi.mock("next/headers", () => ({
  headers: async () => new Headers({ Authorization: "Bearer viewer-example" }),
}));

const asOf = "2026-12-11T04:15:00Z";
const base = {
  asOf, windowDays: 30, primaryModel: "Primary", standbyModel: "Standby", standbyDailyLimit: 10,
  generated: null, cached: null,
  latency: { samples: 0, p50Ms: null, p95Ms: null, sloP95Ms: 30000, minimumSamples: 20 },
};

afterEach(() => vi.unstubAllGlobals());

describe("模型运行", () => {
  it("separates standby generation from reuse of an archived answer", async () => {
    const fetch = vi.fn().mockResolvedValue(Response.json({
      ...base,
      generated: { model: "Standby", completedAt: asOf, route: "standby" },
      cached: { originalModel: "Archive", completedAt: asOf },
      latency: { ...base.latency, samples: 21, p50Ms: 6000, p95Ms: 31000 },
    }));
    vi.stubGlobal("fetch", fetch);
    const html = renderToStaticMarkup(await ModelOperationsPage());
    expect(html).toContain("备用接手");
    expect(html).toContain("原答案模型 Archive");
    expect(html).toContain("31 秒");
    expect(html).toContain("超出告警阈值");
    expect(fetch).toHaveBeenCalledWith(expect.stringMatching(/\/operations\/models$/),
      expect.objectContaining({ headers: { Authorization: "Bearer viewer-example" }, cache: "no-store" }));
  });

  it("shows missing evidence and insufficient samples", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json(base)));
    const html = renderToStaticMarkup(await ModelOperationsPage());
    expect(html).toContain("暂无可核实记录");
    expect(html).toContain("样本不足");
    expect(html).toContain("<dd>—</dd>");
    expect(html).not.toContain("<dd>0 秒</dd>");
  });

  it("does not classify older configuration records as standby", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json({
      ...base,
      generated: { model: "Standby", completedAt: asOf, route: "unconfirmed" },
    })));
    const html = renderToStaticMarkup(await ModelOperationsPage());
    expect(html).toContain("路由待确认");
    expect(html).not.toContain("备用接手");
  });

  it.each([[401, "需要运维只读权限"], [503, "暂时无法读取模型运行数据"]])(
    "keeps the status distinct for HTTP %s", async (status, label) => {
      vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(null, { status })));
      const html = renderToStaticMarkup(await ModelOperationsPage());
      expect(html).toContain(label);
      expect(html).not.toContain("配置与实际出答");
    },
  );
});
