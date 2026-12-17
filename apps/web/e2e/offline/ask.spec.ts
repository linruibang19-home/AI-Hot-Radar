import { resolve } from "node:path";
import { TextEncoder } from "node:util";

import { expect, test } from "@playwright/test";

let bundle: string;

// Build just the client component into memory. Playwright serves the fixture
// document itself, with no Next, database or AI service running.
test.beforeAll(async () => {
  const { build } = await import("vite");
  const result = await build({
    configFile: false,
    logLevel: "error",
    resolve: { alias: { "@": resolve(__dirname, "../../src") } },
    oxc: { jsx: { runtime: "automatic" } },
    plugins: [{
      name: "offline-next-navigation",
      enforce: "pre",
      resolveId(id) {
        if (id === "next/navigation" || id === "next/link") return "\0" + id;
      },
      load(id) {
        if (id === "\0next/navigation") {
          return 'export const usePathname = () => "/ask"; export const useRouter = () => ({ prefetch() {} });';
        }
        if (id === "\0next/link") {
          return 'import { createElement } from "react"; export default (props) => createElement("a", props);';
        }
      },
    }],
    define: {
      "process.env.NODE_ENV": JSON.stringify("production"),
      "process.env.DISPLAY_TIMEZONE": "undefined",
    },
    build: {
      write: false,
      lib: {
        entry: resolve(__dirname, "mount-ask.tsx"),
        name: "AskOffline",
        formats: ["iife"],
      },
    },
  });
  const [output] = Array.isArray(result) ? result : [result];
  if (!("output" in output) || output.output[0]?.type !== "chunk") {
    throw new Error("Offline ask fixture did not build");
  }
  bundle = output.output[0].code;
});

type RecordedAsk = {
  body: { question: string; conversationId?: string; timeFrom?: string; timeTo?: string };
  signal: AbortSignal | undefined;
  stream: ReadableStreamDefaultController<Uint8Array>;
};

declare global {
  interface Window {
    asks: RecordedAsk[];
    savedThreads: { conversationId: string; title: string; turns: number; lastAskedAt: string }[];
    savedTurns: Record<string, object[]>;
    resolveSuggestions: (suggestions: string[]) => void;
  }
}

test.beforeEach(async ({ context, page }) => {
  page.on("pageerror", (error) => console.error(error.message));
  await context.route("**/*", (route) => {
    const url = route.request().url();
    if (url === "http://ask.test/") {
      return route.fulfill({
        contentType: "text/html",
        body: '<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><div id="root"></div>',
      });
    }
    if (url === "https://example.com/second-source") {
      return route.fulfill({ contentType: "text/html; charset=utf-8", body: "<h1>原文页面</h1>" });
    }
    return route.abort();
  });
  await page.goto("http://ask.test/");
  await page.addStyleTag({ path: resolve(__dirname, "../../src/app/globals.css") });
  await page.addStyleTag({ path: resolve(__dirname, "../../src/app/reading.css") });
  await page.evaluate(() => {
    window.asks = [];
    window.savedThreads = [];
    window.savedTurns = {};
    window.fetch = async (input, init) => {
      const url = new URL(String(input), location.origin);
      if (url.searchParams.has("threads")) return Response.json({ threads: window.savedThreads });
      const thread = url.searchParams.get("conversation");
      if (thread) return Response.json({ turns: window.savedTurns[thread] ?? [] });
      if (url.searchParams.has("suggestions")) {
        return new Promise((resolve) => {
          window.resolveSuggestions = (suggestions) => resolve(Response.json({ suggestions }));
        });
      }
      if (!url.searchParams.has("stream")) throw new Error("Unexpected request");
      return new Response(
        new ReadableStream<Uint8Array>({
          start(stream) {
            // Deliberately leave the stream writable after abort to replay
            // already-buffered events racing the switch to a new conversation.
            window.asks.push({
              body: JSON.parse(String(init?.body)),
              signal: init?.signal ?? undefined,
              stream,
            });
          },
        }),
      );
    };
  });
  await page.addScriptTag({ content: bundle });
});

function frame(event: string, payload: object): number[] {
  return [...new TextEncoder().encode(`event: ${event}\ndata: ${JSON.stringify(payload)}\n\n`)];
}

function answer(question: string, id: string, fields: object = {}) {
  return frame("answer", {
    question,
    conversationId: id,
    queryId: id,
    answerMarkdown: `已回答 ${question}`,
    refused: false,
    limitations: [],
    citations: [],
    considered: [],
    ...fields,
  });
}

test("appends the final answer and keeps the conversation for follow-ups", async ({ page }) => {
  const input = page.getByRole("textbox", { name: "问题" });
  await input.fill("第一条问题");
  await page.getByRole("button", { name: "提问", exact: true }).click();
  const bytes = answer("第一条问题", "first-thread");
  await page.evaluate((data) => {
    const { stream } = window.asks[0];
    stream.enqueue(Uint8Array.from(data.slice(0, 35)));
    stream.enqueue(Uint8Array.from(data.slice(35)));
    stream.close();
  }, bytes);
  await expect(page.locator(".ask-body")).toHaveText("已回答 第一条问题");
  await expect(input).toHaveValue("");
  await input.fill("接着问一个问题");
  await page.getByRole("button", { name: "提问", exact: true }).click();
  expect(await page.evaluate(() => window.asks[1].body)).toEqual({
    question: "接着问一个问题",
    conversationId: "first-thread",
  });
  await expect(page.locator(".ask-body")).toHaveCount(0);
  await page.getByRole("button", { name: "上一轮" }).click();
  await expect(page.locator(".ask-body")).toHaveText("已回答 第一条问题");
  await page.getByRole("button", { name: "下一轮" }).click();
  await expect(page.getByRole("status")).toHaveText("已提交，等待响应");
});

test("offers a retry for a generation failure and keeps the resolved dates", async ({ page }) => {
  const question = "今日 AI 前沿动态";
  const input = page.getByRole("textbox", { name: "问题" });
  await input.fill(question);
  await page.getByRole("button", { name: "提问", exact: true }).click();
  const failed = answer(question, "failed-thread", {
    refused: true,
    refusalReason: "生成服务暂时不可用，请重试。",
    answerMarkdown: "",
    metrics: { refusal_cause: "generation_unavailable" },
    plan: {
      freshness_required: true,
      time_range: { calendar: {
        from: "2026-12-10", to: "2026-12-10", text: "2026-12-10", wholeDays: true,
      } },
    },
  });
  await page.evaluate((data) => {
    window.asks[0].stream.enqueue(Uint8Array.from(data));
    window.asks[0].stream.close();
  }, failed);
  await expect(page.getByRole("alert")).toHaveText("生成服务暂时不可用，请重试");
  await expect(page.locator(".ask-refusal")).toHaveCount(0);
  await expect(input).toHaveValue(question);
  await page.getByRole("button", { name: "重试", exact: true }).click();
  expect(await page.evaluate(() => window.asks[1].body)).toEqual({
    question, timeFrom: "2026-12-10", timeTo: "2026-12-10",
  });
  await page.evaluate((data) => {
    window.asks[1].stream.enqueue(Uint8Array.from(data));
    window.asks[1].stream.close();
  }, answer(question, "good-thread"));
  await expect(page.locator(".ask-body")).toHaveText(`已回答 ${question}`);
});

for (const width of [1440, 1920]) {
  test(`${width}px 桌面长回答、固定输入区和引用面板`, async ({ page }, info) => {
    const viewport = { width, height: 900 };
    await page.setViewportSize(viewport);
    await page.evaluate(() => {
      window.savedThreads = [{
        conversationId: "saved-thread",
        title: "官方发布说明和迁移指南",
        turns: 2,
        lastAskedAt: "2026-12-09",
      }];
      window.savedTurns["saved-thread"] = ["发布说明在哪？", "历史版本有哪些变化？"].map((question, index) => ({
        question,
        queryId: "saved-answer-" + index,
        conversationId: "saved-thread",
        answerMarkdown: "已保存的回答",
        refused: false,
        citations: [],
        limitations: [],
        askedAt: "2026-12-09",
      }));
    });

    const input = page.getByRole("textbox", { name: "问题" });
    const submit = page.getByRole("button", { name: "提问", exact: true });
    async function complete(question: string, index: number, fields: object) {
      await input.fill(question);
      await submit.click();
      await page.evaluate(({ index, data }) => {
        window.asks[index].stream.enqueue(Uint8Array.from(data));
        window.asks[index].stream.close();
      }, { index, data: answer(question, "workspace-" + index, { conversationId: "workspace", ...fields }) });
      await expect(page.locator(".chat-question")).toHaveText(question);
      await expect(page.locator(".ask-body")).toBeVisible();
    }
    await complete("OpenAI Java SDK 的发布说明在哪里？", 0, {});
    const question = "OpenAI Java SDK v4.119.0 更新了什么？";
    const excerpt = "api: group Completions usage and costs by completion window. " +
      "离线样本中的附加原文设为长段落，用于检验列表的短摘录和右侧面板的全文边界。".repeat(5) +
      "长摘录末尾。";
    await complete(question, 1, {
      askedAt: "2026-12-09T04:30:00Z",
      plan: { time_range: null },
      answerMarkdown: [
        "这轮先核对 v4.119.0，再区分版本说明、迁移指引和相邻版本的变更。官方 GitHub 发布页是这一轮的主要来源 [1]。",
        "### 版本与来源",
        "目标版本为 **v4.119.0**。可从引用直接查看所用段落，然后打开完整发布说明 [1]。",
        "### 阅读时的核对顺序",
        "- 先确认页面上的 tag 与提问相符。\n- 再阅读变更列表对应条目。\n- 需要升级时，检查项目锁定的版本与运行环境。",
        "### 与历史版本对照",
        ...Array.from({ length: 20 }, (_, index) => "逐项对照 " + (index + 1) + "。按发布标签比较对应的官方段落。"),
      ].join("\n\n"),
      citations: [{
        number: 1, title: "OpenAI Java SDK v4.119.0", itemId: "release",
        sourceName: "OpenAI GitHub Releases", sourceTier: "primary",
        url: "https://github.com/openai/openai-java/releases/tag/v4.119.0",
        publishedAt: "2026-12-05T08:00:00+08:00",
        supportScore: 0.93,
        claim: "按完成窗口分组统计用量和费用。",
        excerpt,
      }],
      metrics: { total_ms: 4800, stages_ms: { generate: 2500 }, channels: { dense: 37, sparse: 20 } },
    });

    const sidebar = page.locator(".sidebar");
    const rail = page.locator(".ask-rail");
    const readingPanel = page.locator(".ask-workspace .chat");
    await expect(page.locator("summary.ask-history-title")).toBeVisible();
    const closed = await readingPanel.boundingBox();
    expect(closed?.x).toBe((await sidebar.boundingBox())!.width + 22);
    await page.locator("summary.ask-history-title").click();
    await expect(page.locator(".ask-history")).toHaveAttribute("open", "");
    expect((await readingPanel.boundingBox())!.width).toBeLessThan(closed!.width);
    const boxes = await Promise.all([sidebar.boundingBox(), rail.boundingBox(), readingPanel.boundingBox()]);
    const [navBounds, railBounds, readingBounds] = boxes;
    if (!navBounds || !railBounds || !readingBounds) throw new Error("桌面三个区域应可见");
    expect(railBounds.x - navBounds.x - navBounds.width).toBe(22);
    expect(readingBounds.x - railBounds.x - railBounds.width).toBeCloseTo(12);
    const navigation = sidebar.getByRole("link", { name: "全部 AI 动态" });
    await expect(navigation).toHaveCSS("color", "rgb(63, 66, 71)");
    await expect(navigation).toHaveCSS("font-weight", "550");
    await expect(sidebar.getByRole("link", { name: "RAG 问答" })).toHaveCSS("font-weight", "700");
    await expect(sidebar.getByRole("navigation", { name: "运维导航" })).toHaveCSS("border-top-width", "1px");
    expect(await rail.evaluate((el) => getComputedStyle(el).backgroundColor))
      .not.toEqual(await readingPanel.evaluate((el) => getComputedStyle(el).backgroundColor));
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);

    await expect(page.locator(".chat-turn")).toHaveCount(1);
    await expect(page.locator(".chat-head-count")).toHaveText("第 2 / 2 轮");
    await expect(page.locator(".funnel")).not.toHaveAttribute("open", "");
    await expect(page.getByRole("heading", { name: "版本与来源" })).toBeVisible();
    const log = page.locator(".chat-log");
    const dateControl = page.getByRole("button", { name: /^检索时间/ });
    const before = await page.locator(".ask-form").boundingBox();
    const beforeDate = await dateControl.boundingBox();
    expect(before && before.y + before.height).toBeLessThanOrEqual(viewport.height);
    expect(beforeDate && beforeDate.y + beforeDate.height).toBeLessThanOrEqual(viewport.height);
    expect(await page.evaluate(() => document.documentElement.scrollHeight)).toBe(viewport.height);
    await log.evaluate(el => { el.scrollTop = el.scrollHeight; });
    expect(await log.evaluate(el => el.scrollTop)).toBeGreaterThan(0);
    expect(await page.locator(".ask-form").boundingBox()).toEqual(before);
    expect(await dateControl.boundingBox()).toEqual(beforeDate);
    await page.getByRole("button", { name: "上一轮" }).click();
    await expect(page.locator(".chat-question")).toHaveText("OpenAI Java SDK 的发布说明在哪里？");
    await page.getByRole("button", { name: "下一轮" }).click();
    await expect(page.locator(".chat-question")).toHaveText(question);
    expect(await log.evaluate(el => el.scrollTop)).toBe(0);
    await page.getByRole("button", { name: /^检索时间/ }).click();
    await expect(page.getByLabel("开始日期")).toBeInViewport();
    await page.getByRole("button", { name: /^检索时间/ }).click();
    await expect(page.getByRole("button", { name: /官方发布说明和迁移指南/ })).toBeInViewport();
    await page.screenshot({ path: info.outputPath("workspace-desktop.png"), animations: "disabled" });

    await page.locator(".ask-sources summary").click();
    const row = page.locator(".ask-source");
    await expect(row.locator(".ask-source-meta")).toHaveText("OpenAI GitHub Releases · 发布 2026-12-05");
    await expect(row.locator(".ask-source-snippet")).toHaveText(/^api: group Completions.+…$/);
    await expect(row).not.toContainText("长摘录末尾");
    await expect(row).not.toContainText("本文据此写道");
    expect(await page.locator(".ask-form").boundingBox()).toEqual(before);
    expect(await dateControl.boundingBox()).toEqual(beforeDate);
    await row.scrollIntoViewIfNeeded();
    await expect(row.locator(".ask-source-snippet")).toBeInViewport();
    await page.screenshot({ path: info.outputPath("source-list.png"), animations: "disabled" });

    const source = row.getByRole("button", { name: "OpenAI Java SDK v4.119.0" });
    await source.focus();
    await page.keyboard.press("Enter");
    const panel = page.getByRole("dialog", { name: "OpenAI Java SDK v4.119.0" });
    await expect(panel.locator("blockquote")).toHaveText(excerpt);
    await expect(panel.getByText("一手", { exact: true })).toBeVisible();
    await expect(panel.getByRole("link", { name: "站内详情" })).toHaveAttribute("href", "/items/release");
    await expect(panel.getByRole("link", { name: /阅读原文/ })).toHaveAttribute(
      "href", "https://github.com/openai/openai-java/releases/tag/v4.119.0",
    );
    await page.screenshot({ path: info.outputPath("source-panel.png"), animations: "disabled" });
    await page.keyboard.press("Escape");
    await expect(source).toBeFocused();
    await row.getByRole("button", { name: "返回答案中的引用 1" }).click();
    await expect(page.locator(".cite-ref").first()).toBeFocused();

    await page.getByRole("button", { name: /官方发布说明和迁移指南/ }).click();
    await expect(page.locator(".chat-question")).toHaveText("历史版本有哪些变化？");
    await expect(page.locator(".chat-turn")).toHaveCount(1);
    await expect(page.locator(".chat-head-count")).toHaveText("第 2 / 2 轮");
  });
}

for (const width of [1440, 1920]) {
  test(`shows timed progress and indexes news bullets at ${width}px`, async ({ page }, info) => {
    await page.setViewportSize({ width, height: width === 1440 ? 900 : 1080 });
    const question = "本周的图像编辑工具有哪些新功能？";
    await page.getByRole("textbox", { name: "问题" }).fill(question);
    await page.getByRole("button", { name: "提问", exact: true }).click();
    const send = async (data: number[]) => page.evaluate(bytes =>
      window.asks[0].stream.enqueue(Uint8Array.from(bytes)), data);
    await expect(page.locator(".ask-steps [aria-current]")).toHaveCount(0);
    await send(frame("stage", { stage: "select", evidence: 8 }));
    await send(frame("stage", { stage: "generate", started: true }));
    await expect(page.locator(".ask-steps [aria-current]")).toHaveText("生成答案");
    await expect(page.locator(".ask-steps")).toContainText("8 段");
    await expect(page.getByRole("timer")).toHaveText(/已用 [1-9]\d* 秒/);
    await expect(page.getByRole("button", { name: "停止", exact: true })).toBeInViewport();
    const file = "wait-" + width + ".png";
    await page.screenshot({ path: process.env.READING_OUTPUT ? resolve(process.env.READING_OUTPUT, file) : info.outputPath(file), animations: "disabled" });
    await send(frame("delta", { text: "支持编辑" }));
    await expect(page.locator(".ask-wait")).toContainText("草稿");
    await send([...frame("delta", { text: "标题" }), ...frame("delta", { text: "和背景" })]);
    await expect(page.locator(".ask-draft")).toHaveText("支持编辑标题和背景");
    await send(answer(question, "news", {
      answerMarkdown: "- **分层导出** 支持独立编辑标题。\n- **局部修改** 可以替换背景。",
    }));
    await expect(page.getByRole("timer")).toHaveCount(0);
    await expect(page.locator(".ask-draft")).toHaveCount(0);
    if (width === 1920) {
      await page.locator(".answer-index").getByText("局部修改").click();
      await expect(page.locator(".ask-point-title").last()).toBeFocused();
    }
  });
}

test("updates real progress and keeps refusal notes and retrieval details on demand", async ({ page }, info) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  const question = "DeepSeek 最新模型有哪些？价格呢？";
  const input = page.getByRole("textbox", { name: "问题" });
  await input.fill(question);
  await page.getByRole("button", { name: "提问", exact: true }).click();
  await expect(page.getByRole("heading", { name: question, exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "停止", exact: true })).toBeVisible();
  const progress = page.locator(".ask-progress");
  await expect(progress).toHaveText("已提交，等待响应");

  for (const [stage, label] of [
    ["rerank", "正在筛选原文"],
    ["generate", "正在整理答案"],
    ["support", "正在核对引用"],
  ]) {
    await page.evaluate((data) => window.asks[0].stream.enqueue(Uint8Array.from(data)), frame("stage", { stage }));
    await expect(progress).toHaveText(label);
  }

  await page.evaluate((data) => {
    const { stream } = window.asks[0];
    stream.enqueue(Uint8Array.from(data));
    stream.close();
  }, answer(question, "pricing-evidence-gap", {
    refused: true,
    answerMarkdown: "",
    refusalReason: "站内原文不足以确认现行报价。",
    limitations: ["需要官方价目表来核实现行输入价和输出价。"],
    plan: { query_type: "concept" },
    metrics: { stages_ms: { sparse: 29033 }, total_ms: 58465, channels: { dense: 60, sparse: 40 } },
  }));
  await expect(progress).toHaveCount(0);
  await expect(page.getByText("站内原文不足以确认现行报价。")).toBeVisible();
  await expect(page.getByText("需要官方价目表", { exact: false })).toBeHidden();
  await expect(page.locator(".funnel-steps")).toBeHidden();
  await page.screenshot({ path: info.outputPath("desktop-reading.png"), animations: "disabled" });
  await page.getByText("查看核验说明").click();
  await expect(page.getByText("需要官方价目表", { exact: false })).toBeVisible();
  await page.getByText("检索详情").click();
  await expect(page.locator(".funnel-steps")).toBeVisible();
  await page.getByRole("button", { name: "修改问题" }).click();
  await expect(input).toHaveValue(question);
  await expect(input).toBeFocused();
});

test("restores a question when the stream closes before the final answer", async ({ page }) => {
  const input = page.getByRole("textbox", { name: "问题" });
  await input.fill("断流测试问题");
  await page.getByRole("button", { name: "提问", exact: true }).click();
  await page.evaluate((data) => {
    const { stream } = window.asks[0];
    stream.enqueue(Uint8Array.from(data));
    stream.close();
  }, frame("delta", { text: "尚未完成的草稿" }));
  await expect(page.getByRole("alert")).toContainText("回答中断");
  await expect(input).toHaveValue("断流测试问题");
  await expect(page.locator(".ask-draft, .ask-body, .is-pending")).toHaveCount(0);
  await page.getByRole("button", { name: "提问", exact: true }).click();
  expect(await page.evaluate(() => window.asks[1].body.question)).toBe("断流测试问题");
  await page.evaluate((data) => {
    const { stream } = window.asks[1];
    stream.enqueue(Uint8Array.from(data));
    stream.close();
  }, answer("断流测试问题", "retried-thread"));
  await expect(page.locator(".ask-body")).toHaveText("已回答 断流测试问题");
  await expect(page.getByRole("alert")).toHaveCount(0);
});

test("cancels an old request without letting it modify the new conversation", async ({ page }) => {
  const input = page.getByRole("textbox", { name: "问题" });
  const submit = page.locator(".ask-submit");
  await input.fill("被取消的问题");
  await submit.click();
  await expect(page.locator(".is-pending")).toContainText("被取消的问题");
  await page.getByRole("button", { name: "新建对话" }).click();
  expect(await page.evaluate(() => window.asks[0].signal?.aborted)).toBe(true);
  await expect(input).toHaveValue("");
  await expect(submit).toBeEnabled();

  await input.fill("新对话的问题");
  await submit.click();
  await page.evaluate((data) => {
    const { stream } = window.asks[0];
    stream.enqueue(Uint8Array.from(data));
    stream.close();
  }, answer("被取消的问题", "old-thread"));
  await expect(page.locator(".is-pending")).toContainText("新对话的问题");
  await expect(page.getByRole("button", { name: "停止", exact: true })).toBeVisible();
  await expect(page.locator(".ask-body")).toHaveCount(0);
  expect(await page.evaluate(() => sessionStorage.getItem("ahr:conversation"))).toBeNull();

  await page.evaluate((data) => {
    const { stream } = window.asks[1];
    stream.enqueue(Uint8Array.from(data));
    stream.close();
  }, answer("新对话的问题", "new-thread"));
  await expect(page.locator(".ask-body")).toHaveText("已回答 新对话的问题");
  expect(await page.evaluate(() => sessionStorage.getItem("ahr:conversation"))).toBe("new-thread");
});

for (const { name, viewport, narrow } of [
  { name: "桌面", viewport: { width: 1366, height: 900 }, narrow: false },
  { name: "窄屏", viewport: { width: 390, height: 844 }, narrow: true },
]) {
  test(`${name}可先选日期、停止与断流重试，并打开对应原文`, async ({ page }, info) => {
    await page.setViewportSize(viewport);
    const question = "这几天有什么可核对的更新？";
    const input = page.getByRole("textbox", { name: "问题" });
    const trigger = page.getByRole("button", { name: /^检索时间/ });
    const submit = page.getByRole("button", { name: "提问", exact: true });
    await expect(trigger).toHaveText("检索时间 自动");
    await input.fill(question);
    await trigger.click();
    const from = page.getByLabel("开始日期");
    const to = page.getByLabel("结束日期");
    const apply = page.getByRole("button", { name: "应用日期" });
    await from.fill("2026-12-03");
    await to.fill("2026-12-02");
    await expect(apply).toBeDisabled();
    await expect(page.getByText("结束日期不能早于开始日期。")).toBeVisible();
    await expect(submit).toBeDisabled();
    await to.fill("2026-12-05");
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(viewport.width);
    await page.screenshot({ path: info.outputPath("date-selection.png") });
    await apply.click();
    await expect(trigger).toHaveText("检索时间 2026-12-03 至 2026-12-05");

    await submit.click();
    await expect(page.getByRole("status")).toHaveText("已提交，等待响应");
    await expect(page.getByRole("button", { name: "停止", exact: true })).toBeVisible();
    const expected = { question, timeFrom: "2026-12-03", timeTo: "2026-12-05" };
    expect(await page.evaluate(() => window.asks[0].body)).toEqual(expected);
    await page.getByRole("button", { name: "停止", exact: true }).click();
    expect(await page.evaluate(() => window.asks[0].signal?.aborted)).toBe(true);
    await expect(page.getByRole("status")).toHaveText("已停止回答");
    expect(await page.evaluate(() => window.asks.length)).toBe(1);
    await expect(input).toHaveValue(question);
    await expect(trigger).toHaveText("检索时间 2026-12-03 至 2026-12-05");

    const retry = page.getByRole("button", { name: "重试", exact: true });
    await retry.click();
    await page.evaluate((data) => {
      window.asks[0].stream.enqueue(Uint8Array.from(data));
      window.asks[0].stream.close();
      window.asks[1].stream.close();
    }, answer(question, "stopped-late"));
    await expect(page.getByRole("alert")).toHaveText("回答中断");
    await expect(input).toHaveValue(question);
    await expect(trigger).toHaveText("检索时间 2026-12-03 至 2026-12-05");
    await expect(page.locator(".ask-body")).toHaveCount(0);
    await retry.click();
    expect(await page.evaluate(() => window.asks.map((request) => request.body))).toEqual([
      expected, expected, expected,
    ]);

    const citations = [1, 2].map((number) => ({
      number,
      itemId: `source-${number}`,
      title: `官方公告 ${number}`,
      sourceName: "测试信源",
      observedAt: "2026-12-05T10:30:00+08:00",
      url: number === 2 ? "https://example.com/second-source" : "https://example.com/first-source",
      sourceTier: "primary",
      excerpt: `这是第 ${number} 条引用对应的原文段落。`,
    }));
    await page.evaluate((data) => {
      window.asks[2].stream.enqueue(Uint8Array.from(data));
      window.asks[2].stream.close();
    }, answer(question, "verified-answer", {
      answerMarkdown: "第一项更新 [1]，第二项更新 [2]。\n\n- 官方发布文档列出了对应的功能变化 [2]。",
      citations,
      metrics: { total_ms: 4800, stages_ms: { generate: 2500 }, channels: { dense: 37, sparse: 20 } },
    }));
    await expect(page.getByRole("alert")).toHaveCount(0);
    await expect(page.getByRole("heading", { name: question })).toBeVisible();
    await expect(page.locator(".ask-body")).toBeVisible();
    await expect(page.locator(".funnel")).not.toHaveAttribute("open", "");
    await expect(page.locator(".funnel-steps")).toBeHidden();
    await page.screenshot({ path: info.outputPath("research-note.png"), animations: "disabled" });
    // Open the second occurrence of the same number and return to that marker.
    const second = page.getByRole("button", { name: /^查看来源 2/ }).last();
    if (narrow) {
      await second.click();
    } else {
      await second.focus();
      await page.keyboard.press("Enter");
    }
    const evidence = page.getByRole("dialog", { name: "官方公告 2" });
    await expect(evidence).toHaveAttribute("data-state", "open");
    await expect(evidence).toContainText("这是第 2 条引用对应的原文段落。");
    await expect(evidence).not.toContainText("这是第 1 条引用");
    await expect(evidence).toContainText("收录 2026-12-05");
    await expect(page.locator(".ask-sources")).not.toHaveAttribute("open", "");
    await expect(evidence.getByRole("button", { name: "关闭" })).toBeFocused();
    await page.keyboard.press("Shift+Tab");
    await expect(evidence.getByRole("link", { name: /阅读原文/ })).toBeFocused();
    await page.screenshot({ path: info.outputPath("selected-citation.png"), animations: "disabled" });
    const bounds = await evidence.boundingBox();
    expect(bounds && Math.round(bounds.x + bounds.width)).toBe(viewport.width);
    expect(bounds && Math.round(bounds.y + bounds.height)).toBe(viewport.height);
    expect(bounds && (narrow ? bounds.y > 0 : bounds.y === 0 && bounds.x > 0)).toBe(true);
    const original = evidence.getByRole("link", { name: /阅读原文/ });
    await expect(original).toHaveAttribute("href", citations[1].url);
    const [popup] = await Promise.all([page.context().waitForEvent("page"), original.click()]);
    await expect(popup.getByRole("heading", { name: "原文页面" })).toBeVisible();
    await popup.close();
    if (narrow) await evidence.getByRole("button", { name: "关闭" }).click();
    else await page.keyboard.press("Escape");
    await expect(evidence).toHaveCount(0);
    await expect(second).toBeFocused();

    await trigger.click();
    await expect(from).toHaveValue("2026-12-03");
    await expect(to).toHaveValue("2026-12-05");
    await page.getByRole("button", { name: "恢复自动" }).click();
    await input.fill("继续问一个问题");
    await submit.click();
    expect(await page.evaluate(() => window.asks[3].body)).toEqual({
      question: "继续问一个问题", conversationId: "verified-answer",
    });
  });
}

test("a read error leaves a newer draft intact and offers a retry of the failed question", async ({
  page,
}) => {
  const input = page.getByRole("textbox", { name: "问题" });
  const range = page.getByRole("button", { name: /^检索时间/ });
  const selectDay = async (day: string) => {
    await range.click();
    await page.getByLabel("开始日期").fill(day);
    await page.getByLabel("结束日期").fill(day);
    await page.getByRole("button", { name: "应用日期" }).click();
  };
  await selectDay("2026-12-08");
  await input.fill("先提交的原问题");
  await page.locator(".ask-submit").click();
  await input.fill("正在编辑的新问题");
  await page.evaluate(() => window.asks[0].stream.error(new Error("disconnected")));
  await expect(page.getByRole("alert")).toContainText("网络错误");
  await expect(input).toHaveValue("正在编辑的新问题");
  await selectDay("2026-12-09");
  await expect(page.getByRole("alert")).toContainText("先提交的原问题 · 2026-12-08");
  await page.getByRole("button", { name: "重试", exact: true }).click();
  expect(await page.evaluate(() => window.asks[1].body)).toEqual({
    question: "先提交的原问题", timeFrom: "2026-12-08", timeTo: "2026-12-08",
  });
  await expect(input).toHaveValue("正在编辑的新问题");
  await expect(range).toHaveText("检索时间 2026-12-09");
});

test("late follow-up suggestions stay out of the fresh conversation", async ({ page }) => {
  await page.getByRole("textbox", { name: "问题" }).fill("旧对话的问题");
  await page.locator(".ask-submit").click();
  await page.evaluate((data) => {
    const { stream } = window.asks[0];
    stream.enqueue(Uint8Array.from(data));
    stream.close();
  }, answer("旧对话的问题", "answered-thread"));
  await expect(page.locator(".ask-body")).toBeVisible();
  await page.getByRole("button", { name: "新建对话" }).click();
  await page.evaluate(() => window.resolveSuggestions(["迟到的追问建议"]));
  await expect(page.getByRole("button", { name: "迟到的追问建议" })).toHaveCount(0);
});

test("offers a clarification before distinguishing a refusal in the same thread", async ({ page }) => {
  const input = page.getByRole("textbox", { name: "问题" });
  const question = "那它上周有哪些更新？";
  const clarification = "你指的是「OpenAI Java SDK」还是「OpenAI Python SDK」？";
  await input.fill(question);
  await page.locator(".ask-submit").click();
  await page.evaluate((data) => {
    const { stream } = window.asks[0];
    stream.enqueue(Uint8Array.from(data));
    stream.close();
  }, answer(question, "entity-thread", {
    kind: "clarification", answerMarkdown: clarification,
    metrics: { route: "clarification" },
  }));
  await expect(page.getByRole("status")).toHaveText(clarification);
  await expect(page.locator(".ask-refusal, .ask-source, .funnel")).toHaveCount(0);

  await input.fill("OpenAI Python SDK");
  await page.locator(".ask-submit").click();
  expect(await page.evaluate(() => window.asks[1].body)).toMatchObject({
    question: "OpenAI Python SDK", conversationId: "entity-thread",
  });
  await page.evaluate((data) => {
    const { stream } = window.asks[1];
    stream.enqueue(Uint8Array.from(data));
    stream.close();
  }, answer("OpenAI Python SDK", "entity-thread", {
    queryId: "entity-refusal", refused: true, answerMarkdown: "",
    refusalReason: "检索范围内没有找到该实体的原文证据",
  }));
  await expect(page.locator(".ask-refusal")).toContainText("检索范围内没有找到该实体的原文证据");
  await page.getByRole("button", { name: "上一轮" }).click();
  await expect(page.getByRole("status")).toHaveText(clarification);
});

const timeCases = [
  {
    name: "跨周",
    from: "2026-11-30T00:00:00+08:00",
    to: "2026-12-07T00:00:00+08:00",
    calendar: {
      from: "2026-11-30", to: "2026-12-06", text: "2026-11-30 至 2026-12-06", wholeDays: true,
    },
  },
  {
    name: "跨月",
    from: "2026-11-01T00:00:00+08:00",
    to: "2026-12-01T00:00:00+08:00",
    calendar: {
      from: "2026-11-01", to: "2026-11-30", text: "2026-11-01 至 2026-11-30", wholeDays: true,
    },
  },
  {
    name: "滚动窗口",
    from: "2026-12-07T10:05:00+08:00",
    to: "2026-12-08T10:05:00+08:00",
    calendar: {
      from: "2026-12-07", to: "2026-12-08",
      text: "2026-12-07 10:05 至 2026-12-08 10:05（截止时刻不含）", wholeDays: false,
    },
  },
];

for (const { name, from, to, calendar } of timeCases) {
  test(`${name}使用同一组检索日期，并按含首末日的日期重新提问`, async ({ page }) => {
    await page.getByRole("textbox", { name: "问题" }).fill("有哪些近期更新？");
    await page.locator(".ask-submit").click();
    await page.evaluate((data) => {
      const { stream } = window.asks[0];
      stream.enqueue(Uint8Array.from(data));
      stream.close();
    }, answer("有哪些近期更新？", "date-check", {
      plan: {
        query_type: "recent_updates",
        freshness_required: true,
        time_range: { from, to, calendar },
      },
      metrics: { fused: 2 },
      citations: [
        {
          number: 1, itemId: "dated", title: "有发布时间的原文", sourceName: "测试信源",
          publishedAt: `${calendar.from}T10:05:00+08:00`,
          observedAt: `${calendar.to}T00:30:00+08:00`,
          url: "https://example.com/published", sourceTier: "primary",
        },
        {
          number: 2, itemId: "undated", title: "缺少发布时间的原文", sourceName: "测试信源",
          publishedAt: null, observedAt: new Date(`${calendar.to}T00:30:00+08:00`).toISOString(),
          url: "https://example.com/observed", sourceTier: "primary",
        },
      ],
    }));

    await expect(page.locator(".ask-plan-range")).toHaveText(`检索范围 · ${calendar.text}`);
    await page.locator(".funnel summary.funnel-line").click();
    const trace = page.locator(".funnel-facts dd").filter({ hasText: calendar.text });
    await expect(trace).toBeVisible();
    await expect(trace).toContainText("按发布时间，缺失时按收录时间");
    await page.locator(".ask-sources summary").click();
    const sourceDates = page.locator(".ask-source .ask-source-meta");
    await expect(sourceDates.nth(0)).toContainText(`发布 ${calendar.from}`);
    await expect(sourceDates.nth(1)).toContainText(`收录 ${calendar.to}`);
    await expect(sourceDates.nth(1)).not.toContainText("发布");

    await page.getByText("改时间范围", { exact: true }).click();
    const start = page.getByLabel("从", { exact: true });
    const end = page.getByLabel("到", { exact: true });
    const apply = page.getByRole("button", {
      name: calendar.wholeDays ? "用这个范围重问" : "按整日重问",
    });
    await expect(start).toHaveValue(calendar.from);
    await expect(end).toHaveValue(calendar.to);
    await expect(apply).toBeDisabled();
    await start.fill("2026-12-09");
    await expect(apply).toBeDisabled();
    await start.fill(calendar.to);
    await apply.click();
    expect(await page.evaluate(() => window.asks[1].body)).toMatchObject({
      question: "有哪些近期更新？", timeFrom: calendar.to, timeTo: calendar.to,
    });
  });
}
