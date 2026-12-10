import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import RagAcceptancePage from "./page";

vi.mock("next/headers", () => ({
  headers: async () => new Headers({ Authorization: "Bearer viewer-example" }),
}));

const profile = {
  release: "a".repeat(40),
  generator: "deepseek-v4-flash",
  generationConfig: "b".repeat(64),
  prompt: "rag-answer-v11",
  retrieval: "c".repeat(64),
};

afterEach(() => vi.unstubAllGlobals());

describe("问答验收", () => {
  it("shows historical scores while the archived profile is incomplete", async () => {
    const fetch = vi.fn().mockResolvedValue(Response.json(profile));
    vi.stubGlobal("fetch", fetch);
    const html = renderToStaticMarkup(await RagAcceptancePage());
    expect(html).toContain("待验收");
    expect(html).toContain("未记录");
    expect(html).toContain("历史基线通过");
    expect(html).toContain(profile.prompt);
    expect(html).not.toContain("验收通过");
    expect(fetch).toHaveBeenCalledWith(
      expect.stringMatching(/\/api\/v1\/admin\/operations\/rag-profile$/),
      expect.objectContaining({ headers: { Authorization: "Bearer viewer-example" } }),
    );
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

  it("renders only the authorization notice when the viewer is denied", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(null, { status: 401 })));
    const html = renderToStaticMarkup(await RagAcceptancePage());
    expect(html).toContain("需要运维只读权限");
    expect(html).not.toContain("历史评测基线");
  });
});
