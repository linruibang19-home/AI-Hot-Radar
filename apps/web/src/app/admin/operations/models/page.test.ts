import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ModelOperationsPage from "./page";

const asOf = "2026-12-11T04:15:00Z";
const base = {
  asOf, windowDays: 30, primaryModel: "Primary", standbyModel: "Standby", standbyDailyLimit: 10,
  generated: null, cached: null,
  latency: { samples: 0, p50Ms: null, p95Ms: null, sloP95Ms: 30000, minimumSamples: 20 },
};

const origin = "99999999-1111-4abc-bbbb-000000000001";
const query = "99999999-1111-4abc-bbbb-000000000002";
const counts = { exact: 2, semantic: 1, miss: 5, refresh: 6, legacy: 11, unknown: 4 };
const hit = {
  completedAt: asOf, queryId: query, originId: origin, candidates: 0,
  mode: "exact", status: "cached", totalMs: 117, stages: { lookup: 92 },
};

async function renderActivity(cacheCounts: typeof counts, traces: unknown[]) {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json({ ...base, cacheCounts, traces })));
  return renderToStaticMarkup(await ModelOperationsPage());
}

let sequence = 0;
beforeEach(() => vi.stubEnv("AHR_ADMIN_VIEWER_TOKEN", `viewer-example-${++sequence}`));
afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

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
    expect(html).toContain('href="/ops#latency-stages"');
    expect(html).toContain("30 秒");
    expect(html).toContain("6 秒");
    const widths = [...html.matchAll(/<i style="width:([\d.]+)%"/g)].map((match) => Number(match[1]));
    expect(widths).toHaveLength(3);
    expect(widths[0]).toBeCloseTo(600 / 31);
    expect(widths[1]).toBe(100);
    expect(widths[2]).toBeCloseTo(3000 / 31);
    expect(fetch).toHaveBeenCalledWith(expect.stringMatching(/\/operations\/models$/),
      expect.objectContaining({ headers: { Authorization: "Bearer viewer-example-1" }, cache: "no-store" }));
    expect(html).not.toContain("备用上限");
  });

  it("shows missing evidence and insufficient samples", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json(base)));
    const html = renderToStaticMarkup(await ModelOperationsPage());
    expect(html).toContain("暂无可核实记录");
    expect(html).toContain("样本不足");
    expect(html).toContain("<dd>—</dd>");
    expect(html).not.toContain("<dd>0 秒</dd>");
    expect(html).toContain("尚未提供缓存分类统计");
  });

  it("counts only classified reads and links a hit to the original retrieval", async () => {
    const html = await renderActivity(counts, [
      { ...hit, request_id: "secret-rid", question: "secret-question", fingerprint: "secret-hash" },
      { ...hit, mode: "semantic", queryId: null, originId: null },
      {
        ...hit, queryId: origin, originId: null, mode: "refresh", candidates: 82,
        status: "answered", totalMs: 4981,
        stages: { dense: 0, sparse: 150, retrieval: 698, generate: 3907, support: 166 },
      },
    ]);
    expect(html).toContain('role="radiogroup"');
    expect(html.match(/type="radio"/g)).toHaveLength(4);
    expect(html).toContain("37.5%");
    expect(html).toContain("3 / 8 轮命中");
    for (const label of ["精确命中", "语义命中", "未命中", "主动刷新", "Agent Trace"]) {
      expect(html).toContain(label);
    }
    expect(html).toContain(`href="/ask/${origin}">查看原始检索记录`);
    expect(html).toContain(`href="/ask/${query}">查看本轮问答`);
    expect(html).toContain("原始检索记录不可用");
    expect(html).toContain("本轮候选 82 条");
    expect(html).toContain("关键词召回");
    expect(html).toContain("0 ms");
    expect(html).toContain("3.907 s");
    expect(html).toContain("117 ms");
    expect(html).toContain("92 ms");
    const bars = [...html.matchAll(/class="ops-attempt-total".*?<i style="width:([\d.]+)%"/g)];
    expect(bars.map(match => Math.round(Number(match[1])))).toEqual([2, 2, 100]);
    expect(html).not.toContain("secret-");
    const first = html.split("</details>")[0];
    expect(first).not.toContain("3.907 s");
    expect(first).not.toContain("检索合计");
  });

  it("does not turn refresh-only windows or unclassified legacy traffic into a zero hit rate", async () => {
    const html = await renderActivity({ ...counts, exact: 0, semantic: 0, miss: 0 }, [
      { ...hit, mode: "legacy", status: "refused", originId: null, totalMs: null, stages: {} },
    ]);
    expect(html).toContain("暂无可统计的缓存读取");
    expect(html).toContain("无法区分未命中和主动刷新");
    expect(html).toContain("本轮没有分阶段计时");
    expect(html).not.toContain("0.0%");
  });

  it("reports a genuine zero rate even without any recent trace rows", async () => {
    const html = await renderActivity({ ...counts, exact: 0, semantic: 0 }, []);
    expect(html).toContain("0.0%");
    expect(html).toContain("统计期内暂无问答记录");
  });

  it.each([
    { originId: "../admin/sources" }, { originId: query }, { mode: "miss" },
    { stages: { lookup: -5 } }, { stages: { generate: 8000 } },
  ])("rejects invalid traces %j", async (fields) => {
    const html = await renderActivity(counts, [{ ...hit, ...fields }]);
    expect(html).toContain("暂时无法读取模型运行数据");
    expect(html).not.toContain("查看原始检索记录");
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

  it.each([401, 503])(
    "shows read unavailability for HTTP %s", async (status) => {
      vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(null, { status })));
      const html = renderToStaticMarkup(await ModelOperationsPage());
      expect(html).toContain("暂时无法读取模型运行数据");
      expect(html).not.toContain("配置与实际出答");
    },
  );
});
