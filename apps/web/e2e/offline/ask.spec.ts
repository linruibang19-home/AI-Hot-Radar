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
  body: { question: string; conversationId?: string };
  signal: AbortSignal | undefined;
  stream: ReadableStreamDefaultController<Uint8Array>;
};

declare global {
  interface Window {
    asks: RecordedAsk[];
    resolveSuggestions: (suggestions: string[]) => void;
  }
}

test.beforeEach(async ({ page }) => {
  page.on("pageerror", (error) => console.error(error.message));
  await page.route("**/*", (route) =>
    route.request().url() === "http://ask.test/"
      ? route.fulfill({ contentType: "text/html", body: '<div id="root"></div>' })
      : route.abort(),
  );
  await page.goto("http://ask.test/");
  await page.evaluate(() => {
    window.asks = [];
    window.fetch = async (input, init) => {
      const url = new URL(String(input), location.origin);
      if (url.searchParams.has("threads")) return Response.json({ threads: [] });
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
    HTMLElement.prototype.scrollIntoView = () => {};
  });
  await page.addScriptTag({ content: bundle });
});

function frame(event: string, payload: object): number[] {
  return [...new TextEncoder().encode(`event: ${event}\ndata: ${JSON.stringify(payload)}\n\n`)];
}

function answer(question: string, id: string) {
  return frame("answer", {
    question,
    conversationId: id,
    queryId: id,
    answerMarkdown: `已回答 ${question}`,
    refused: false,
    limitations: [],
    citations: [],
    considered: [],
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
  await expect(page.locator(".ask-body")).toHaveText("已回答 第一条问题");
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
  await expect(submit).toBeDisabled();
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

test("a read error leaves a newer draft intact and offers a retry of the failed question", async ({
  page,
}) => {
  const input = page.getByRole("textbox", { name: "问题" });
  await input.fill("先提交的原问题");
  await page.locator(".ask-submit").click();
  await input.fill("正在编辑的新问题");
  await page.evaluate(() => window.asks[0].stream.error(new Error("disconnected")));
  await expect(page.getByRole("alert")).toContainText("网络错误");
  await expect(input).toHaveValue("正在编辑的新问题");
  await page.getByRole("button", { name: "重试", exact: true }).click();
  expect(await page.evaluate(() => window.asks[1].body.question)).toBe("先提交的原问题");
  await expect(input).toHaveValue("正在编辑的新问题");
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
