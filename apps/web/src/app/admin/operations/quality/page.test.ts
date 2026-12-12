import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import RagAcceptancePage from "./page";

const profile = {
  release: "a".repeat(40),
  generator: "deepseek-v4-flash",
  generationConfig: "b".repeat(64),
  prompt: "rag-answer-v11",
  retrieval: "c".repeat(64),
};

let sequence = 0;
beforeEach(() => vi.stubEnv("AHR_ADMIN_VIEWER_TOKEN", `viewer-example-${++sequence}`));
afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

describe("问答验收", () => {
  it("shows historical scores while the archived profile is incomplete", async () => {
    const fetch = vi.fn().mockResolvedValue(Response.json(profile));
    vi.stubGlobal("fetch", fetch);
    const html = renderToStaticMarkup(await RagAcceptancePage());
    expect(html).toContain("待验收");
    expect(html).toContain("1 / 5 项匹配");
    expect(html).toContain("4 项配置缺少核对记录");
    expect(html).toContain("历史成绩仅供参考");
    expect(html).toContain("未记录");
    expect(html).toContain("历史基线通过");
    expect(html).not.toContain(profile.prompt);
    expect(html).not.toContain(profile.release);
    expect(html).not.toContain(profile.generationConfig);
    expect(html).not.toContain(profile.retrieval);
    expect(html).not.toContain("验收通过");
    expect(fetch).toHaveBeenCalledWith(
      expect.stringMatching(/\/api\/v1\/admin\/operations\/rag-profile$/),
      expect.objectContaining({ headers: { Authorization: "Bearer viewer-example-1" } }),
    );
  });

  it("explains model drift separately from an incomplete historical record", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json({ ...profile, generator: "Other" })));
    const html = renderToStaticMarkup(await RagAcceptancePage());
    expect(html).toContain("主用生成模型与评测记录不同，4 项配置缺少核对记录");
    expect(html).toContain("0 / 5 项匹配");
    expect(html).not.toContain("验收通过");
  });

  it("keeps incomplete runtime metadata visible", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(
      Response.json({ ...profile, generator: null, generationConfig: null }),
    ));
    const html = renderToStaticMarkup(await RagAcceptancePage());
    expect(html).toContain("未提供");
    expect(html).toContain("待验收");
  });

  it.each([503, 200])("shows unavailable when Core fails or returns malformed metadata (%i)", async (status) => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(
      Response.json({ ...profile, release: "latest" }, { status }),
    ));
    const html = renderToStaticMarkup(await RagAcceptancePage());
    expect(html).toContain("运行配置暂时无法读取");
    expect(html).toContain("历史基线通过");
  });

  it("keeps the public historical baseline when Core denies the service credential", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(null, { status: 401 })));
    const html = renderToStaticMarkup(await RagAcceptancePage());
    expect(html).toContain("运行配置暂时无法读取");
    expect(html).toContain("历史评测基线");
  });
});
