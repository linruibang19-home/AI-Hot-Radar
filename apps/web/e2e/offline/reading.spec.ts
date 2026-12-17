import { expect, test } from "@playwright/test";
import { resolve } from "node:path";
import { readFileSync } from "node:fs";

let bundle: string;
let styles: string;
const site = "https://reading.test";
const pages = ["app/globals", "app/reading", "features/operations/status-view", "features/operations/attempt-activity"];
test.beforeAll(async () => {
  const { build } = await import("vite");
  const result = await build({
    configFile: false, logLevel: "error",
    resolve: { alias: { "@": resolve(__dirname, "../../src") } },
    oxc: { jsx: { runtime: "automatic" } },
    plugins: [{
      name: "fixture-navigation", enforce: "pre",
      resolveId(id) { if (["next/navigation", "next/link"].includes(id)) return "\0" + id; },
      load(id) {
        if (id === "\0next/navigation") return 'export const usePathname=()=>location.pathname, useRouter=()=>({prefetch(){},back:()=>history.back()}),notFound=()=>{throw Error("404")}';
        if (id === "\0next/link") return 'import {createElement} from "react";export default ({prefetch,scroll,...props})=>createElement("a",props)';
      },
    }],
    define: {
      "process.env.NODE_ENV": JSON.stringify("production"), "process.env.DISPLAY_TIMEZONE": "undefined",
      "process.env.PUBLIC_BASE_URL": JSON.stringify(site), "process.env.API_BASE_URL": JSON.stringify(site), "process.env.AI_SERVICE_URL": JSON.stringify(site),
      "process.env.AHR_ADMIN_VIEWER_TOKEN": JSON.stringify("offline-test-fixture"),
    },
    build: { write: false, lib: { entry: resolve(__dirname, "mount-reading.tsx"), name: "Reading", formats: ["iife"] } },
  });
  const [output] = Array.isArray(result) ? result : [result];
  if (!("output" in output) || output.output[0]?.type !== "chunk") throw Error("offline bundle missing");
  bundle = output.output[0].code;
  styles = pages.map(name => readFileSync(resolve(__dirname, "../../src/" + name + ".css"), "utf8")).join("\n");
});

for (const width of [1440, 1920]) {
  test(width + "px 从精选、筛选和日报追问，核对事件、原文和缓存追踪", async ({ context, page }, info) => {
    const errors: string[] = [];
    page.on("pageerror", error => { errors.push(error.message); console.error(error.message); });
    page.on("console", msg => { if (msg.type() === "error") errors.push(msg.text()); });
    await context.route("**/*", route => {
      const url = new URL(route.request().url());
      if (url.origin === "https://original.test") return route.fulfill({ contentType: "text/html; charset=utf-8", body: "<h1>原始发布说明</h1>" });
      if (url.origin !== site) { errors.push("external request"); return route.abort(); }
      if (url.pathname === "/bundle.js") return route.fulfill({ contentType: "application/javascript", body: bundle });
      return route.fulfill({ contentType: "text/html; charset=utf-8", body: '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="icon" href="data:,"><title>AI Hot Radar · 离线验收</title><style>' + styles + '</style><body><div id="root"></div><script src="/bundle.js"></script></body></html>' });
    });
    await page.setViewportSize({ width, height: width === 1440 ? 900 : 1080 });
    await page.clock.setFixedTime(new Date("2026-12-17T02:15:00Z"));
    const shot = async (name: string) => {
      await expect(page).toHaveTitle(/离线验收/);
      await expect(page.locator("main h1").first()).toBeVisible();
      await expect(page.locator('[role="alert"]')).toHaveCount(0);
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
      expect(errors).toEqual([]);
      if (["ask", "trace", "items"].includes(name)) {
        const region = name === "ask" ? ".chat-turn" : name === "trace" ? ".ops-attempts" : ".all-feed";
        const used = Math.round((await page.locator(region).boundingBox())!.width);
        console.log(width, name, "used px", used);
        if (width === 1920) expect(used).toBeGreaterThanOrEqual(name === "items" ? 1280 : 1450);
        if (name === "ask") expect((await page.locator(".ask-body").boundingBox())!.width).toBeLessThanOrEqual(840);
      }
      const file = name + "-" + width + ".png";
      await page.screenshot({ path: process.env.READING_OUTPUT ? resolve(process.env.READING_OUTPUT, file) : info.outputPath(file), animations: "disabled" });
    };
    await page.goto(site);
    await expect(page.locator(".selected-feed .card").first()).toBeInViewport();
    await expect(page.locator(".reading-index")).toBeInViewport();
    await shot("selected");
    await page.locator(".reading-stream .follow-up").first().click();
    const draft = page.getByRole("textbox", { name: "问题" });
    await expect(draft).toHaveValue(/图像编辑模型开放分层导出/);
    await expect(page.locator(".chat-turn")).toHaveCount(0);
    await page.getByRole("button", { name: /新建对话/ }).click();
    await expect(draft).toHaveValue("");
    await page.goto(site + "/items");
    await expect(page.locator(".all-feed .card")).toHaveCount(5);
    await shot("items");
    await page.locator(".tabs").getByText("模型发布").click();
    await page.getByRole("searchbox").fill("导出");
    await page.getByRole("button", { name: "搜索" }).click();
    await expect(page.locator(".all-feed .card")).toHaveCount(1);
    const filtered = page.url();
    await page.locator(".card-title a").click();
    await expect(page.locator(".detail-body .follow-up")).toBeVisible();
    expect(JSON.parse(await page.locator('script[type="application/ld+json"]').innerText()).url).toBe("https://original.test/paper/0");
    await shot("item");
    await page.locator(".back-link").click();
    await expect(page).toHaveURL(filtered);
    await expect(page.getByRole("searchbox")).toHaveValue("导出");
    await page.goto(site + "/stories");
    await page.locator(".event-card .card-title a").click();
    await expect(page.locator(".story-timeline .tl-row")).toHaveCount(2);
    await page.goto(site + "/reports");
    await expect(page.getByText("查看事件脉络")).toHaveCount(1);
    await shot("report");
    await page.locator(".report-story-actions .follow-up").first().click();
    await expect(draft).toHaveValue(/单独修改/);
    await page.goto(site + "/reports");
    await page.getByText("查看事件脉络").click();
    await expect(page.locator(".story-overview")).toBeVisible();
    await shot("event");
    await page.locator(".page-head .follow-up").click();
    await expect(draft).toHaveValue(/图像编辑工具开放分层导出/);
    await draft.fill("核对这个版本的交付格式");
    await expect(page.locator(".chat-turn")).toHaveCount(0);
    await page.goto(site + "/ask");
    await expect(page.locator(".chat-head-count")).toHaveText("第 3 / 3 轮");
    await page.getByLabel("跳转轮次").selectOption("0");
    await expect(page.locator(".chat-question")).toHaveText("图像编辑有什么新进展？");
    await page.getByLabel("跳转轮次").selectOption("2");
    await expect(page.locator(".source-index button").first()).toBeInViewport();
    await expect(page.locator(".funnel")).not.toHaveAttribute("open", "");
    if (width === 1920) {
      const section = page.locator(".answer-index button").last();
      await expect(section).toBeInViewport();
      await section.click();
      await expect(page.locator(".ask-section-title").last()).toBeFocused();
      await page.locator(".chat-log").evaluate(el => el.scrollTop = 0);
      await page.locator(".ask-section-title").last().evaluate(el => (el as HTMLElement).blur());
    } else {
      await expect(page.locator(".answer-index")).toBeHidden();
    }
    await shot("ask");
    await page.locator(".source-index button").first().click();
    const panel = page.getByRole("dialog");
    await expect(panel.locator("blockquote")).toContainText("单独替换标题");
    await expect(panel.getByText(/查看事件/)).toHaveAttribute("href", "/stories/layered-images");
    await shot("citation");
    const opened = context.waitForEvent("page");
    await panel.getByText(/阅读原文/).click();
    const original = await opened;
    await expect(original).toHaveURL("https://original.test/paper/0");
    await expect(original.locator("h1")).toHaveText("原始发布说明");
    await original.close();
    await page.keyboard.press("Escape");
    await expect(page.locator(".source-index button").first()).toBeFocused();
    await page.goto(site + "/admin/operations/models");
    await expect(page.locator(".ops-rate strong")).toHaveText("46.3%");
    await expect(page.locator(".ops-attempt")).toHaveCount(6);
    // Reparse the exact initial markup and styles without any script or event
    // listeners. A server-rendered visitor can filter before hydration.
    const staticPage = await context.newPage();
    await staticPage.setViewportSize(page.viewportSize()!);
    const html = await page.locator(".ops-attempts").evaluate(node => node.outerHTML);
    await staticPage.setContent('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><style>' +
      styles + '</style><body class="ops-view">' + html + '</body></html>');
    const tab = staticPage.getByRole("radio", { name: /缓存命中/ });
    // Observe the very first frame after a real click without installing an app handler.
    await staticPage.evaluate(() => {
      document.addEventListener("click", () => {
        const start = performance.now();
        requestAnimationFrame(() => {
          const rows = Array.from(document.querySelectorAll<HTMLElement>(".ops-attempt"));
          document.body.dataset.visible = String(rows.filter(row => row.offsetHeight).length);
          document.body.dataset.elapsed = (performance.now() - start).toFixed(1);
        });
      }, { capture: true, once: true });
    });
    await tab.click();
    await expect(staticPage.locator("body")).toHaveAttribute("data-visible", "2");
    console.log(width, "first filter frame ms", await staticPage.locator("body").getAttribute("data-elapsed"));
    await staticPage.keyboard.press("ArrowRight");
    await expect(staticPage.getByRole("radio", { name: /未命中或刷新/ })).toBeChecked();
    await expect(staticPage.locator('.ops-attempt:visible:not([data-group="fresh"])')).toHaveCount(0);
    await staticPage.locator(".ops-attempt:visible summary").first().click();
    await expect(staticPage.locator(".ops-attempt[open]")).toContainText("关键词召回");
    await staticPage.close();
    await page.locator(".ops-attempt summary").first().click();
    await expect(page.locator(".ops-attempt[open]")).toContainText("关键词召回");
    await page.locator("#attempt-history").evaluate(el => window.scrollBy(0, el.getBoundingClientRect().top - 32));
    await shot("trace");
    await page.getByRole("radio", { name: /失败或拒答/ }).click();
    await expect(page.locator(".ops-attempt:visible")).toHaveCount(2);
    await page.getByRole("radio", { name: /缓存命中/ }).click();
    await expect(page.locator(".ops-attempt:visible")).toHaveCount(2);
    await page.locator(".ops-attempt:visible summary").first().click();
    await expect(page.locator(".ops-attempt[open]:visible")).not.toContainText("检索合计");
    await shot("cache");
    await page.locator(".ops-attempt[open]:visible").getByText(/查看原始检索记录/).click();
    await expect(page.locator(".chat-question")).toContainText("图像分层导出");
    await expect(page.locator("main h1")).toHaveText("RAG 问答记录");
    expect(errors).toEqual([]);
  });
}
