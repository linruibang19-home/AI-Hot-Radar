import { isCount, isRecord, isTimestamp, operationsReader } from "./admin-read";

export const routeLabels = {
  primary: "主用出答",
  standby: "备用接手",
  unconfirmed: "路由待确认",
} as const;

export const cacheLabels = {
  exact: "精确命中", semantic: "语义命中", miss: "未命中", refresh: "主动刷新",
  legacy: "旧记录未区分", unknown: "无缓存记录",
} as const;

export const resultLabels = {
  answered: "已回答", cached: "已复用", refused: "拒答", failed: "失败",
  clarified: "待澄清", unknown: "未记录",
} as const;

export const stageLabels = {
  lookup: "缓存与向量准备", retrieval: "检索合计", plan: "问题规划", embed: "向量化",
  dense: "稠密召回", sparse: "关键词召回", temporal: "时间召回", fuse: "融合",
  rerank: "重排", select: "证据筛选", parent: "段落扩展", generate: "生成",
  numeric_audit: "数字核对", support: "支持度核验",
} as const;

export type CacheCounts = Record<keyof typeof cacheLabels, number>;
export type AttemptTrace = {
  queryId: string | null;
  originId: string | null;
  completedAt: string;
  mode: keyof typeof cacheLabels;
  status: keyof typeof resultLabels;
  candidates: number | null;
  totalMs: number | null;
  stages: Partial<Record<keyof typeof stageLabels, number>>;
};

function validId(value: unknown) {
  return value === null || (typeof value === "string"
    && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value));
}

function isTrace(value: unknown): value is AttemptTrace {
  if (!isRecord(value) || !isTimestamp(value.completedAt) || !isRecord(value.stages)) return false;
  const hit = value.mode === "exact" || value.mode === "semantic";
  return validId(value.queryId) && validId(value.originId)
    && (value.originId === null || (hit && value.originId !== value.queryId))
    && typeof value.mode === "string" && Object.hasOwn(cacheLabels, value.mode)
    && typeof value.status === "string" && Object.hasOwn(resultLabels, value.status)
    && (value.candidates === null || isCount(value.candidates))
    && (value.totalMs === null || isCount(value.totalMs))
    && Object.entries(value.stages).every(([key, ms]) => Object.hasOwn(stageLabels, key)
      && (!hit || key === "lookup") && isCount(ms));
}

function isActivity(counts: unknown, traces: unknown) {
  // Older workers still serve the latency and model sections during a rollout.
  if (counts === undefined && traces === undefined) return true;
  return isRecord(counts) && Object.keys(cacheLabels).every(key => isCount(counts[key]))
    && Array.isArray(traces) && traces.length <= 12 && traces.every(isTrace);
}

export type ModelOperations = {
  asOf: string;
  windowDays: number;
  primaryModel: string | null;
  standbyModel: string | null;
  standbyDailyLimit: number | null;
  generated: { model: string; completedAt: string; route: keyof typeof routeLabels } | null;
  cached: { originalModel: string | null; completedAt: string } | null;
  cacheCounts?: CacheCounts;
  traces?: AttemptTrace[];
  latency: {
    samples: number;
    p50Ms: number | null;
    p95Ms: number | null;
    sloP95Ms: number;
    minimumSamples: number;
  };
};

function nullableModel(value: unknown): boolean {
  return value === null || (typeof value === "string" && value.trim().length > 0);
}

function isSnapshot(value: unknown): value is ModelOperations {
  if (!isRecord(value) || !isTimestamp(value.asOf) || !isCount(value.windowDays) || value.windowDays === 0) {
    return false;
  }
  const { generated, cached, latency } = value;
  return nullableModel(value.primaryModel) && nullableModel(value.standbyModel)
    && isActivity(value.cacheCounts, value.traces)
    && (value.standbyDailyLimit === null || isCount(value.standbyDailyLimit))
    && (generated === null || (
      isRecord(generated) && typeof generated.model === "string" && nullableModel(generated.model)
      && isTimestamp(generated.completedAt)
      && typeof generated.route === "string" && Object.hasOwn(routeLabels, generated.route)
    ))
    && (cached === null || (
      isRecord(cached) && nullableModel(cached.originalModel) && isTimestamp(cached.completedAt)
    ))
    && isRecord(latency) && isCount(latency.samples)
    && isCount(latency.sloP95Ms) && latency.sloP95Ms > 0
    && isCount(latency.minimumSamples) && latency.minimumSamples > 0
    && (latency.samples === 0
      ? latency.p50Ms === null && latency.p95Ms === null
      : isCount(latency.p50Ms) && isCount(latency.p95Ms) && latency.p95Ms >= latency.p50Ms);
}

export const fetchModelOperations = operationsReader("models", isSnapshot);
