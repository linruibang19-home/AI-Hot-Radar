import { describe, expect, it } from "vitest";
import { latencyVerdict, modelVerdict, releaseVerdict, sourceVerdict } from "./status";
import type { SourceObservation } from "./status";

const profile = {
  release: "abc123",
  generator: "MiniMax-M4",
  generationConfig: "model-config-1",
  prompt: "prompt-1",
  retrieval: "retrieval-1",
};

describe("运维工作台状态", () => {
  it("evaluates the tested profile and keeps a different model pending", () => {
    expect(releaseVerdict(profile, profile, true).label).toBe("验收通过");
    expect(releaseVerdict(profile, profile, false).label).toBe("验收未通过");
    expect(releaseVerdict(profile, { ...profile, generator: "deepseek-v4-flash" }, true).label).toBe("待验收");
    expect(releaseVerdict(profile, { ...profile, retrieval: "retrieval-2" }, true).label).toBe("待验收");
    expect(releaseVerdict(profile, { ...profile, release: "abc124" }, true).label).toBe("待验收");
    expect(releaseVerdict(profile, { ...profile, generationConfig: "another-route" }, true).label).toBe("待验收");
  });

  it("requires complete fingerprints on both sides", () => {
    const incomplete = { ...profile, prompt: null };
    expect(releaseVerdict(incomplete, incomplete, true).label).toBe("待验收");
  });

  it("distinguishes backup success, primary success and an unknown backend", () => {
    expect(modelVerdict("MiniMax", "DeepSeek", "DeepSeek").label).toBe("备用接手");
    expect(modelVerdict("MiniMax", "DeepSeek", "MiniMax").label).toBe("主用出答");
    expect(modelVerdict("MiniMax", "DeepSeek", null).label).toBe("暂无成功记录");
    expect(modelVerdict("MiniMax", "DeepSeek", "other").label).toBe("出答模型待确认");
  });

  it("requires enough requests before labeling a p95 breach", () => {
    expect(latencyVerdict(63.4, 19, 20, 30).label).toBe("样本不足");
    expect(latencyVerdict(null, 32, 20, 30).label).toBe("样本不足");
    expect(latencyVerdict(63.4, 32, 20, 30).label).toBe("超出告警阈值");
    expect(latencyVerdict(30, 20, 20, 30).label).toBe("在告警阈值内");
  });

  const emptyRun = { discovered: 0, attempted: 0, accepted: 0, inserted: 0 };
  const activeSource: SourceObservation = { configured: true, runtime: "active", run: emptyRun };

  it("distinguishes no new content, failed full text and no record", () => {
    expect(sourceVerdict(activeSource).label).toBe("无新内容");
    expect(sourceVerdict({
      ...activeSource,
      run: { ...emptyRun, discovered: 2, attempted: 2 },
    }).label).toBe("全文未通过");
    expect(sourceVerdict({ ...activeSource, run: null }).label).toBe("暂无运行记录");
    expect(sourceVerdict({ ...activeSource, runtime: "metadata_only" }).label).toBe("仅元数据");
    expect(sourceVerdict({
      ...activeSource,
      run: { ...emptyRun, discovered: 1, attempted: 1, accepted: 1 },
    }).label).toBe("采集正常");
  });

  it("keeps configuration pause and runtime quarantine distinct", () => {
    expect(sourceVerdict({ ...activeSource, runtime: "quarantined" }).group).toBe("attention");
    expect(sourceVerdict({
      ...activeSource,
      configured: false,
      runtime: "quarantined",
    })).toMatchObject({ label: "已暂停", group: "paused" });
  });
});
