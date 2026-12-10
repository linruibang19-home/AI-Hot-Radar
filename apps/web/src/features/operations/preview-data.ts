import evaluation from "../../data/eval-summary.json";
import { historicalReleasePassed } from "../../lib/rag-release";
import type { ModelProfile, SourceObservation } from "./status";

export const previewAsOf = "2026-12-10T23:55:00+08:00";

export const deployment: ModelProfile = {
  release: "bdb6f4e",
  generator: "MiniMax-M4",
  prompt: null,
  retrieval: null,
};

export const historicalEvaluation = {
  profile: {
    release: null,
    generator: evaluation.release.snapshot.generationModel,
    prompt: null,
    retrieval: null,
  } satisfies ModelProfile,
  passed: historicalReleasePassed,
  questions: evaluation.goldenQuestions,
  cutoff: evaluation.release.snapshot.cutoff.split("T")[0],
  items: evaluation.release.snapshot.items,
  recall: evaluation.release.retrieval["recall@20"],
  coverage: evaluation.release.generation.citation_coverage,
  support: evaluation.release.generation.support_supported,
};

export const modelRun = {
  primary: "MiniMax-M4",
  standby: "deepseek-v4-flash",
  lastSuccessful: "deepseek-v4-flash",
  failedAt: "2026-12-10T23:52:24+08:00",
  httpStatus: 429,
  providerCode: 2062,
  p95Seconds: 63.4,
  samples: 32,
  minimumSamples: 20,
  alertAt: 30,
  target: 20,
};

export const siteSummary = {
  successfulCrawls: 245,
  reportAt: "2026-12-10T21:08:07+08:00",
  backupAt: "2026-12-09T23:52:34+08:00",
};

type PreviewSource = SourceObservation & {
  id: string;
  name: string;
  type: string;
  priority: string;
  checkedAt: string | null;
  note: string;
};

export const sources: PreviewSource[] = [
  {
    id: "infoq",
    name: "InfoQ 中文",
    type: "RSS → 正文",
    priority: "P1",
    configured: true,
    runtime: "quarantined",
    checkedAt: null,
    run: null,
    note: "当前运行状态为隔离。样例里没有可归属到同一轮的采集明细。",
  },
  {
    id: "paddle",
    name: "百度 PaddlePaddle Releases",
    type: "GitHub Release",
    priority: "P1",
    configured: true,
    runtime: "metadata_only",
    checkedAt: "2026-12-10T23:16:00+08:00",
    run: { discovered: 2, attempted: 2, accepted: 0, inserted: 0 },
    note: "已发现发布条目，正文未通过全文门禁。两个条目均未新增入库。",
  },
  {
    id: "claude",
    name: "Claude Platform Release Notes",
    type: "官方更新日志",
    priority: "P0",
    configured: true,
    runtime: "active",
    checkedAt: "2026-12-10T23:55:00+08:00",
    run: { discovered: 0, attempted: 0, accepted: 0, inserted: 0 },
    note: "轮询正常完成，本轮没有新内容。",
  },
  {
    id: "venturebeat",
    name: "VentureBeat AI",
    type: "媒体站点",
    priority: "P1",
    configured: false,
    runtime: "active",
    checkedAt: null,
    run: null,
    note: "配置已暂停，等待可稳定回放的官方入口。",
  },
];
