import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fetchOperationsOverview } from "@/features/operations/overview-api";
import OperationsOverviewPage from "./page";
import { retryOverview } from "./actions";
import { revalidatePath } from "next/cache";

vi.mock("next/cache", () => ({ revalidatePath: vi.fn() }));

vi.mock("@/features/operations/overview-api", async (original) => ({
  ...await original<typeof import("@/features/operations/overview-api")>(),
  fetchOperationsOverview: vi.fn(),
}));

const asOf = "2026-12-11T07:00:00Z";
const loadSnapshot = vi.mocked(fetchOperationsOverview);

beforeEach(() => loadSnapshot.mockReset());

describe("生产概览首屏", () => {
  const current = {
    asOf, crawl: { succeeded: 10, failed: 0, latestCompletedAt: asOf },
    dailyReport: { periodKey: "2026-12-11", publishedAt: asOf },
    backup: { backupAt: asOf, checksumStatus: "PASSED" },
    rag: { status: "ANSWERED", model: "Demo", completedAt: asOf, cacheReplay: false },
  } as const;

  it.each(["ANSWERED", "FAILED"] as const)("shows old %s as history, without a present-tense verdict", async (status) => {
    const completedAt = "2026-12-08T07:00:00Z";
    loadSnapshot.mockResolvedValue({ state: "ready", snapshot: {
      ...current, rag: { ...current.rag, status, completedAt },
    } });
    const html = renderToStaticMarkup(await OperationsOverviewPage());
    expect(html).toContain("近 72 小时无新样本");
    expect(html).toContain(status === "ANSWERED" ? "上次已回答" : "上次问答失败");
    expect(html).toContain(completedAt);
    expect(html).not.toMatch(/最近执行记录正常|优先查看问答/);
  });

  it("keeps the snapshot time visible without green verdicts when the read failed", async () => {
    loadSnapshot.mockResolvedValue({ state: "stale", snapshot: current });
    const html = renderToStaticMarkup(await OperationsOverviewPage());
    expect(html).toContain("上次快照");
    expect(html).toContain(">重试</button>");
    expect(html).toContain(asOf);
    expect(html).not.toMatch(/正常|data-tone="healthy"/);
  });

  it("retries through the shared cooldown and refreshes only the overview", async () => {
    loadSnapshot.mockResolvedValue({ state: "ready", snapshot: current });
    await retryOverview();
    expect(loadSnapshot).toHaveBeenCalledWith({ retry: true });
    expect(revalidatePath).toHaveBeenCalledWith("/admin/operations");
  });

  it("keeps old checksums visible but does not treat them as a recent backup", async () => {
    loadSnapshot.mockResolvedValue({ state: "ready", snapshot: {
      ...current, backup: { ...current.backup, backupAt: "2026-12-09T00:00:00Z" },
    } });
    const html = renderToStaticMarkup(await OperationsOverviewPage());
    expect(html).toContain("超过 26 小时未更新");
    expect(html).not.toContain("最近执行记录正常");
  });

  it("keeps public navigation available during an upstream failure", async () => {
    loadSnapshot.mockResolvedValue({ state: "unavailable" });
    const html = renderToStaticMarkup(await OperationsOverviewPage());
    expect(html).toContain("暂时无法读取运行数据");
    expect(html).toContain('aria-label="运维状态"');
    expect(html).not.toContain("关键链路");
    expect(loadSnapshot).toHaveBeenCalledWith();
  });

  it("renders valid empty records and missing backup telemetry independently", async () => {
    loadSnapshot.mockResolvedValue({
      state: "ready",
      snapshot: { asOf, crawl: { succeeded: 0, failed: 0, latestCompletedAt: null }, dailyReport: null, rag: null },
    });
    const html = renderToStaticMarkup(await OperationsOverviewPage());
    expect(html).toContain("数据读取于");
    expect(html).toContain("无完成记录");
    expect(html).toContain("暂无已发布日报");
    expect(html).toContain("暂无完成记录");
    expect(html).toContain("未校验");
    expect(html).toContain("暂无校验记录");
    expect(html).toContain("部分链路缺少记录");
    expect(html).not.toContain("最近执行记录正常");
    expect(html).not.toContain("优先查看");
  });

  it.each([
    ["PASSED", "通过"],
    ["FAILED", "失败"],
    ["UNVERIFIED", "未校验"],
  ] as const)("displays the latest backup time with result %s", async (checksumStatus, label) => {
    const backupAt = "2026-12-10T15:58:49Z";
    const backup = { backupAt, checksumStatus, path: "/private/data/backup.dump", sha256: "a".repeat(64) };
    loadSnapshot.mockResolvedValue({
      state: "ready",
      snapshot: {
        asOf, crawl: { succeeded: 0, failed: 0, latestCompletedAt: null }, dailyReport: null, rag: null, backup,
      },
    });
    const html = renderToStaticMarkup(await OperationsOverviewPage());
    expect(html).toContain("备份 SHA‑256");
    expect(html).toContain(`>${label}</span>`);
    expect(html).toContain(`dateTime="${backupAt}"`);
    expect(html).not.toContain(backup.path);
    expect(html).not.toContain(backup.sha256);
    expect(html.includes("优先查看")).toBe(checksumStatus === "FAILED");
  });

  it("distinguishes a fresh answer from a replay or a refusal in the overview", async () => {
    const snapshot = {
      asOf, crawl: { succeeded: 21, failed: 0, latestCompletedAt: asOf },
      dailyReport: { periodKey: "2026-12-11", publishedAt: asOf },
      backup: { backupAt: asOf, checksumStatus: "PASSED" },
    } as const;
    for (const [status, cacheReplay, expected] of [
      ["ANSWERED", false, "最近执行记录正常"],
      ["ANSWERED", true, "最近一轮问答未生成新答案"],
      ["REFUSED", false, "已拒答"],
      ["CLARIFICATION", false, "待澄清"],
      ["FAILED", false, "优先查看问答"],
    ] as const) {
      const rag = { status, model: "Fixture", completedAt: asOf, cacheReplay };
      loadSnapshot.mockResolvedValue({ state: "ready", snapshot: { ...snapshot, rag } });
      const html = renderToStaticMarkup(await OperationsOverviewPage());
      expect(html).toContain(expected);
      expect(html.includes("最近执行记录正常")).toBe(status === "ANSWERED" && !cacheReplay);
      expect(html.includes("优先查看")).toBe(status === "FAILED");
    }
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
    const html = renderToStaticMarkup(await OperationsOverviewPage());
    expect(html).toContain("优先查看");
    expect(html).toContain('href="/admin/operations/sources"');
    expect(html).toContain('href="/reports/daily/2026-12-10"');
    expect(html).toContain("复用历史答案");
  });
});
