import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fetchOperationsOverview } from "@/features/operations/overview-api";
import OperationsOverviewPage from "./page";

vi.mock("next/headers", () => ({
  headers: async () => new Headers({ Authorization: "Bearer viewer-example" }),
}));
vi.mock("@/features/operations/overview-api", async (original) => ({
  ...await original<typeof import("@/features/operations/overview-api")>(),
  fetchOperationsOverview: vi.fn(),
}));

const asOf = "2026-12-11T07:00:00Z";
const loadSnapshot = vi.mocked(fetchOperationsOverview);

beforeEach(() => loadSnapshot.mockReset());

describe("生产概览首屏", () => {
  it("shows authorization and upstream read failures without rendering sample data", async () => {
    for (const [state, label] of [
      ["forbidden", "需要运维只读权限"],
      ["unavailable", "暂时无法读取运行数据"],
    ] as const) {
      loadSnapshot.mockResolvedValue({ state });
      const html = renderToStaticMarkup(await OperationsOverviewPage({}));
      expect(html).toContain(label);
      expect(html).not.toContain("关键链路");
    }
    expect(loadSnapshot).toHaveBeenCalledWith("Bearer viewer-example");
  });

  it("renders valid empty records and missing backup telemetry independently", async () => {
    loadSnapshot.mockResolvedValue({
      state: "ready",
      snapshot: { asOf, crawl: { succeeded: 0, failed: 0, latestCompletedAt: null }, dailyReport: null, rag: null },
    });
    const html = renderToStaticMarkup(await OperationsOverviewPage({}));
    expect(html).toContain("数据读取于");
    expect(html).toContain("无完成记录");
    expect(html).toContain("暂无已发布日报");
    expect(html).toContain("暂无完成记录");
    expect(html).toContain("未接入");
    expect(html).not.toContain("优先查看");
  });

  it("links recorded failures and published reports while identifying a replay", async () => {
    loadSnapshot.mockResolvedValue({
      state: "ready",
      snapshot: {
        asOf,
        crawl: { succeeded: 0, failed: 1, latestCompletedAt: asOf },
        dailyReport: { periodKey: "2026-12-10", publishedAt: asOf },
        rag: { status: "ANSWERED", model: "deepseek-v4-flash", completedAt: asOf, cacheReplay: true },
      },
    });
    const html = renderToStaticMarkup(await OperationsOverviewPage({}));
    expect(html).toContain("优先查看");
    expect(html).toContain('href="/admin/operations/sources"');
    expect(html).toContain('href="/reports/daily/2026-12-10"');
    expect(html).toContain("复用历史答案");
  });
});
