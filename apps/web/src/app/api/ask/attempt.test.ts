import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { nextAskAttempt } from "@/components/AskPanel";

import { POST } from "./route";

function request(headers: Record<string, string> = {}, controller = new AbortController()) {
  return new Request("https://example.test/api/ask?stream=1", {
    method: "POST", headers, signal: controller.signal,
    body: JSON.stringify({ question: "private question", timeFrom: "2026-12-05", timeTo: "2026-12-05" }),
  });
}

const encoder = new TextEncoder();
const progress = "event: stage\ndata: {\"stage\":\"generate\"}\n\n";
const queryId = "a4a494fe-fa12-49ec-a811-002ff144f099";
const answer = (status: string, reason: string) =>
  'event: answer\ndata: ' + JSON.stringify({
    queryId, answerMarkdown: "private answer 原文", citations: [{ excerpt: "private excerpt" }],
    metrics: { execution: { status, reason, candidate_count: 0 } },
  }) + "\n\n";

function upstream(...chunks: (string | Uint8Array)[]) {
  const mock = vi.fn<(url: string, init: RequestInit) => Promise<Response>>(async () => new Response(
    new ReadableStream({
      start(stream) {
        for (const chunk of chunks) stream.enqueue(typeof chunk === "string" ? encoder.encode(chunk) : chunk);
        stream.close();
      },
    }),
  ));
  vi.stubGlobal("fetch", mock);
  return mock;
}

function records() {
  const lines = vi.mocked(console.info).mock.calls;
  expect(JSON.stringify(lines)).not.toMatch(/private|原文|2026-12-05/);
  return lines.map(([line]) => JSON.parse(line));
}

beforeEach(() => {
  vi.spyOn(console, "info").mockImplementation(() => {});
  vi.spyOn(console, "error").mockImplementation(() => {});
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("one terminal record per web attempt", () => {
  it.each([
    ["answered", "verified"], ["failed", "generation_unavailable"],
    ["refused", "no_evidence"], ["clarified", "ambiguous_reference"],
    ["cached", "semantic"], ["cached", "exact"],
  ])("streams %s %s without editing, buffering progress or logging content", async (status, reason) => {
    const terminal = answer(status, reason);
    const bytes = encoder.encode(terminal);
    const split = bytes.indexOf(0xe5) + 1;
    upstream(progress, bytes.slice(0, split), bytes.slice(split, -1), bytes.slice(-1));
    const body = (await POST(request())).body!.getReader();
    expect((await body.read()).value).toEqual(encoder.encode(progress));
    expect(records()).toEqual([]);
    expect((await body.read()).value).toEqual(bytes.slice(0, split));
    expect((await body.read()).value).toEqual(bytes.slice(split, -1));
    expect((await body.read()).value).toEqual(bytes.slice(-1));
    await body.cancel();
    expect(records()).toEqual([expect.objectContaining({
      status, reason, rag_query_id: queryId, candidate_count: 0, latency_ms: expect.any(Number),
    })]);
  });

  it("links retries without reusing a request id or trusting caller ids", async () => {
    const original = nextAskAttempt("private question", { from: "2026-12-05", to: "2026-12-05" });
    const retry = nextAskAttempt(original.question, original.window, original.attempt);
    const { group } = original.attempt;
    expect(retry).toEqual({ ...original, attempt: { group, index: 2 } });
    expect(nextAskAttempt(original.question, original.window).attempt.group).not.toBe(group);
    const first = upstream(progress);
    await (await POST(request({ "x-ahr-question-id": group, "x-request-id": "private" }))).text();
    const second = upstream(answer("answered", "verified"));
    await (await POST(request({
      "x-ahr-question-id": retry.attempt.group, "x-ahr-attempt": String(retry.attempt.index),
    }))).text();
    const calls = [first, second].map(mock => mock.mock.calls[0][1]);
    const ids = calls.map(init => new Headers(init.headers).get("x-request-id"));
    expect(ids[0]).toBeTruthy();
    expect(ids[0]).not.toBe(ids[1]);
    expect(calls[0].body).toEqual(calls[1].body);
    expect(JSON.parse(String(calls[1].body))).toEqual({
      question: retry.question, timeFrom: retry.window!.from, timeTo: retry.window!.to,
    });
    expect(records()).toMatchObject([
      { status: "interrupted", reason: "unexpected_eof", request_id: ids[0], question_id: group, attempt: 1 },
      { status: "answered", request_id: ids[1], question_id: group, attempt: 2 },
    ]);
    expect(records()[0]).not.toHaveProperty("candidate_count");
  });

  it("logs disconnect once even if downstream cancellation races with upstream", async () => {
    const controller = new AbortController();
    const cancel = vi.fn();
    vi.stubGlobal("fetch", async () => new Response(new ReadableStream({
      start(stream) { stream.enqueue(encoder.encode(progress)); }, cancel,
    })));
    const reader = (await POST(request({}, controller))).body!.getReader();
    await reader.read();
    controller.abort();
    await reader.cancel();
    expect(cancel).toHaveBeenCalledOnce();
    expect(records()).toMatchObject([{ status: "cancelled", reason: "client_cancelled" }]);
  });

  it("treats partial terminal frames as interrupted and sanitises untrusted input", async () => {
    upstream(progress + answer("answered", "verified").slice(0, -1));
    await (await POST(request({ "x-ahr-question-id": "private", "x-ahr-attempt": "99" }))).text();
    expect(records()).toMatchObject([{ status: "interrupted", attempt: 1 }]);
  });

  it("records a server error without copying its payload", async () => {
    upstream(progress + 'event: error\ndata: {"error":"private"}\n\n');
    await (await POST(request())).text();
    expect(records()).toMatchObject([{ status: "failed", reason: "stream_error" }]);
  });

  it("distinguishes a reported timeout after progress from early EOF", async () => {
    upstream(progress, 'event: error\ndata: {"code":"timeout","error":"private"}\n\n');
    await (await POST(request())).text();
    expect(records()).toMatchObject([{ status: "timeout", reason: "upstream_timeout" }]);
  });

  it.each([
    [429, "rejected", "rate_limited"], [503, "failed", "service_unavailable"],
    [504, "timeout", "upstream_timeout"],
  ])("records HTTP %i before stream setup", async (http, status, reason) => {
    vi.stubGlobal("fetch", async () => new Response('{"detail":"private"}', { status: http }));
    await POST(request());
    expect(records()).toMatchObject([{ status, reason }]);
  });

  it("does not turn unrecognised metadata into facts or expose it in logs", async () => {
    upstream(answer("private", "private").replace(queryId, "private").replace("count\":0", "count\":null"));
    await (await POST(request())).text();
    expect(records()).toMatchObject([{ status: "delivered", reason: "unclassified" }]);
    expect(records()[0]).not.toHaveProperty("candidate_count");
    expect(records()[0]).not.toHaveProperty("rag_query_id");
  });

  it("classifies a JSON attempt once and ignores an abort after the response", async () => {
    const controller = new AbortController();
    const payload = { queryId, metrics: { execution: { status: "answered", reason: "verified" } } };
    vi.stubGlobal("fetch", async () => Response.json(payload));
    const response = await POST(new Request("https://example.test/api/ask", {
      method: "POST", signal: controller.signal, body: JSON.stringify({ question: "private question" }),
    }));
    controller.abort();
    expect(await response.json()).toEqual(payload);
    expect(records()).toMatchObject([{ status: "answered", reason: "verified" }]);
  });

  it("records a rejected question without contacting the AI service", async () => {
    const mock = upstream();
    const response = await POST(new Request("https://example.test/api/ask", {
      method: "POST", body: "private malformed request",
    }));
    expect(response.status).toBe(400);
    expect(mock).not.toHaveBeenCalled();
    expect(records()).toMatchObject([{ status: "rejected", reason: "invalid_body" }]);
  });

  it("records a transport error without changing its behaviour", async () => {
    vi.stubGlobal("fetch", async () => new Response(new ReadableStream({
      start(stream) { stream.error(new Error("private")); },
    })));
    await expect((await POST(request())).text()).rejects.toThrow("private");
    expect(records()).toMatchObject([{ status: "interrupted", reason: "stream_interrupted" }]);
  });

  it("records timeout before upstream headers once", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", (_: string, init: RequestInit) => new Promise((_, reject) => {
      init.signal!.addEventListener("abort", () => reject(init.signal!.reason));
    }));
    const pending = POST(request());
    await vi.advanceTimersByTimeAsync(90_001);
    expect((await pending).status).toBe(504);
    expect(records()).toMatchObject([{ status: "timeout", reason: "upstream_timeout" }]);
  });

  it("keeps the answer intact when the sink is unavailable", async () => {
    vi.mocked(console.info).mockImplementation(() => { throw new Error("offline"); });
    const payload = answer("answered", "verified");
    upstream(payload);
    expect(await (await POST(request())).text()).toBe(payload);
    expect(console.info).toHaveBeenCalledOnce();
  });

  it("passes through oversized frames without guessing the outcome or retaining their payload", async () => {
    const frame = answer("answered", "verified").replace("private answer", "x".repeat(1024 * 1024));
    upstream(frame.slice(0, -2), "\n", "\n");
    expect(await (await POST(request())).text()).toBe(frame);
    expect(records()).toMatchObject([{ status: "delivered", reason: "frame_too_large" }]);
    expect(records()[0]).not.toHaveProperty("candidate_count");
  });
});
