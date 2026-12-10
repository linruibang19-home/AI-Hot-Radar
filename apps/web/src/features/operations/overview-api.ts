const API_BASE_URL = process.env.API_BASE_URL ?? "http://core-api:8080";

export const ragStatus = {
  ANSWERED: "已回答",
  REFUSED: "已拒答",
  FAILED: "问答失败",
  CLARIFICATION: "待澄清",
} as const;

export type OverviewSnapshot = {
  asOf: string;
  crawl: { succeeded: number; failed: number; latestCompletedAt: string | null };
  dailyReport: { periodKey: string; publishedAt: string | null } | null;
  rag: {
    status: keyof typeof ragStatus;
    model: string | null;
    completedAt: string;
    cacheReplay: boolean;
  } | null;
};

export type OverviewResult =
  | { state: "ready"; snapshot: OverviewSnapshot }
  | { state: "forbidden" | "unavailable" };

function record(value: unknown): value is Record<string, unknown> {
  return Boolean(value && typeof value === "object" && !Array.isArray(value));
}

function timestamp(value: unknown): value is string {
  return typeof value === "string" && /(?:Z|[+-]\d{2}:\d{2})$/.test(value)
    && Number.isFinite(Date.parse(value));
}

function nullableTimestamp(value: unknown): boolean {
  return value === null || timestamp(value);
}

function count(value: unknown): boolean {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function isSnapshot(value: unknown): value is OverviewSnapshot {
  if (!record(value) || !timestamp(value.asOf)) return false;
  const { crawl, dailyReport, rag } = value;
  return record(crawl) && count(crawl.succeeded) && count(crawl.failed)
    && nullableTimestamp(crawl.latestCompletedAt)
    && (dailyReport === null || (
      record(dailyReport) && typeof dailyReport.periodKey === "string"
      && /^\d{4}-\d{2}-\d{2}$/.test(dailyReport.periodKey)
      && nullableTimestamp(dailyReport.publishedAt)
    ))
    && (rag === null || (
      record(rag) && typeof rag.status === "string" && Object.hasOwn(ragStatus, rag.status)
      && (rag.model === null || typeof rag.model === "string")
      && timestamp(rag.completedAt) && typeof rag.cacheReplay === "boolean"
    ));
}

export async function fetchOperationsOverview(authorization: string | null): Promise<OverviewResult> {
  if (!authorization?.startsWith("Bearer ") || !authorization.slice(7).trim()) {
    return { state: "forbidden" };
  }
  try {
    const response = await fetch(`${API_BASE_URL}/api/v1/admin/operations/overview`, {
      headers: { Authorization: authorization },
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.timeout(4000),
    });
    if (response.status === 401 || response.status === 403) return { state: "forbidden" };
    if (response.ok) {
      const snapshot: unknown = await response.json();
      if (isSnapshot(snapshot)) return { state: "ready", snapshot };
    }
  } catch {
    return { state: "unavailable" };
  }
  return { state: "unavailable" };
}
