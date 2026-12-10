import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import OperationsOverviewPage from "../page";
import ModelOperationsPage from "../models/page";
import RagAcceptancePage from "../quality/page";
import SourceOperationsPage from "../sources/page";
import LegacySourcesPage from "../../sources/page";
import { POST } from "./route";
import { issueSession, operationsPath, sessionCookie, sessionLifetime, sessionPath } from "@/features/operations/session";

const requestState = vi.hoisted(() => ({ session: undefined as string | undefined }));
vi.mock("next/headers", () => ({
  headers: async () => new Headers(),
  cookies: async () => ({
    get: () => requestState.session ? { value: requestState.session } : undefined,
  }),
}));

const origin = "https://radar.example.test";
const key = "a".repeat(64);
const viewerToken = "fixture-viewer-token-do-not-deploy";
const asOf = "2026-12-11T00:00:00Z";

const pages = [
  { path: operationsPath, view: "overview", heading: "关键链路", render: () => OperationsOverviewPage({}) },
  { path: `${operationsPath}/quality`, view: "rag-profile", heading: "当前配置验收", render: RagAcceptancePage },
  { path: `${operationsPath}/models`, view: "models", heading: "配置与实际出答", render: ModelOperationsPage },
  { path: `${operationsPath}/sources`, view: "sources", heading: "采集记录",
    render: () => SourceOperationsPage({ searchParams: Promise.resolve({ view: "all" }) }) },
];

const snapshots: Record<string, object> = {
  overview: { asOf, crawl: { succeeded: 1, failed: 0, latestCompletedAt: asOf }, dailyReport: null, rag: null },
  "rag-profile": { release: null, generator: null, generationConfig: null, prompt: null, retrieval: null },
  models: {
    asOf, windowDays: 30, primaryModel: "Fixture model", standbyModel: null, standbyDailyLimit: null,
    generated: null, cached: null, latency: { samples: 0, p50Ms: null, p95Ms: null, minimumSamples: 20, sloP95Ms: 30000 },
  },
  sources: { asOf, sources: [] },
};

function post(params: Record<string, string>, requestOrigin: string | null = origin) {
  return POST(new Request(`${origin}${sessionPath}`, {
    method: "POST",
    headers: requestOrigin ? { Origin: requestOrigin } : {},
    body: new URLSearchParams(params),
  }));
}

beforeEach(() => {
  requestState.session = undefined;
  vi.stubEnv("PUBLIC_BASE_URL", origin);
  vi.stubEnv("AHR_OPERATIONS_ACCESS_KEY", key);
  vi.stubEnv("AHR_ADMIN_VIEWER_TOKEN", viewerToken);
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

describe("运营只读入口", () => {
  it("keeps all four views closed until an authenticated read", async () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    for (const page of pages) {
      const html = renderToStaticMarkup(await page.render());
      expect(html).toContain("需要运维只读权限");
      expect(html).toContain(`action="${sessionPath}"`);
      expect(html).not.toContain(page.heading);
    }
    expect(fetch).not.toHaveBeenCalled();
  });

  it("logs in, reads four views, and logs out without exposing credentials to the browser", async () => {
    const login = await post({ intent: "login", accessKey: key });
    const cookie = login.headers.get("set-cookie") ?? "";
    expect(login.status).toBe(303);
    expect(login.headers.get("location")).toBe(`${origin}${operationsPath}`);
    expect(login.headers.get("cache-control")).toBe("no-store");
    expect(cookie).toContain("HttpOnly");
    expect(cookie).toContain("Secure");
    expect(cookie).toContain("SameSite=strict");
    expect(cookie).toContain(`Path=${operationsPath}`);
    expect(cookie).toContain(`Max-Age=${sessionLifetime}`);
    expect(cookie).not.toContain(key);
    expect(cookie).not.toContain(viewerToken);
    expect(cookie.startsWith(`${sessionCookie}=`)).toBe(true);
    requestState.session = cookie.split(";", 1)[0].slice(sessionCookie.length + 1);

    const fetch = vi.fn(async (input: string) => Response.json(snapshots[input.split("/").at(-1) ?? ""]));
    vi.stubGlobal("fetch", fetch);
    for (const page of pages) {
      const html = renderToStaticMarkup(await page.render());
      expect(html).toContain(page.heading);
      expect(html).toContain(`href="${page.path}" aria-current="page"`);
      for (const destination of pages) expect(html).toContain(`href="${destination.path}"`);
      expect(html).not.toContain(viewerToken);
      expect(html).not.toContain(key);
      expect(html).not.toContain(requestState.session);
      expect(fetch).toHaveBeenLastCalledWith(expect.stringContaining(`/api/v1/admin/operations/${page.view}`),
        expect.objectContaining({ cache: "no-store", headers: { Authorization: `Bearer ${viewerToken}` } }));
    }

    const logout = await post({ intent: "logout" });
    expect(logout.status).toBe(303);
    expect(logout.headers.get("set-cookie")).toContain("Max-Age=0");
    expect(logout.headers.get("set-cookie")).toContain(`Path=${operationsPath}`);
    requestState.session = undefined;
    expect(renderToStaticMarkup(await OperationsOverviewPage({}))).toContain("需要运维只读权限");
    expect(fetch).toHaveBeenCalledTimes(pages.length);
  });

  it.each([
    ["expired", () => issueSession(key, Date.now() - sessionLifetime * 1000)],
    ["rotated", () => issueSession("b".repeat(64))],
    ["tampered", () => issueSession(key).replace(/.$/, (character) => character === "0" ? "1" : "0")],
  ])("rejects an %s session before fetching protected data", async (_reason, session) => {
    requestState.session = session();
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    expect(renderToStaticMarkup(await OperationsOverviewPage({}))).toContain("需要运维只读权限");
    expect(fetch).not.toHaveBeenCalled();
  });

  it("keeps the route closed when the browser key is missing or reuses the Core credential", async () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    for (const invalid of ["", "too-short", key]) {
      vi.stubEnv("AHR_OPERATIONS_ACCESS_KEY", invalid);
      vi.stubEnv("AHR_ADMIN_VIEWER_TOKEN", key);
      expect((await post({ intent: "login", accessKey: key })).status).toBe(503);
      expect(renderToStaticMarkup(await OperationsOverviewPage({}))).toContain("浏览器运维入口尚未启用");
    }
    expect(fetch).not.toHaveBeenCalled();
  });

  it("shows a retry after an incorrect key without setting a session", async () => {
    const denied = await post({ intent: "login", accessKey: "b".repeat(64) });
    expect(denied.headers.get("location")).toBe(`${origin}${operationsPath}?access=denied`);
    expect(denied.headers.has("set-cookie")).toBe(false);
    const page = await OperationsOverviewPage({ searchParams: Promise.resolve({ access: "denied" }) });
    expect(renderToStaticMarkup(page)).toContain("无法登录，请核对访问密钥。");
  });

  it.each(["https://foreign.example.test", "null", null])("rejects cross-site or absent Origin %s", async (value) => {
    for (const intent of ["login", "logout"]) {
      const response = await post({ intent, accessKey: key }, value);
      expect(response.status).toBe(403);
      expect(response.headers.has("set-cookie")).toBe(false);
    }
  });

  it("rejects an oversized form without a supplied Content-Length", async () => {
    const response = await post({ intent: "login", accessKey: key, oversized: "x".repeat(1024) });
    expect(response.status).toBe(400);
    expect(response.headers.has("set-cookie")).toBe(false);
  });

  it("redirects the old sources URL to the protected view", () => {
    expect(LegacySourcesPage).toThrow(expect.objectContaining({
      digest: expect.stringContaining(`${operationsPath}/sources`),
    }));
  });
});
