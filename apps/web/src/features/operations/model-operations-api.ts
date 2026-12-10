import { isCount, isRecord, isTimestamp, readOperations } from "./admin-read";

export const routeLabels = {
  primary: "主用出答",
  standby: "备用接手",
  unconfirmed: "路由待确认",
} as const;

export type ModelOperations = {
  asOf: string;
  windowDays: number;
  primaryModel: string | null;
  standbyModel: string | null;
  standbyDailyLimit: number | null;
  generated: { model: string; completedAt: string; route: keyof typeof routeLabels } | null;
  cached: { originalModel: string | null; completedAt: string } | null;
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

export function fetchModelOperations(authorization: string | null) {
  return readOperations("models", authorization, isSnapshot);
}
