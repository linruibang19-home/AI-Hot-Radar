import { isCount, isRecord, isTimestamp, readOperations } from "./admin-read";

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

function nullableTimestamp(value: unknown): boolean {
  return value === null || isTimestamp(value);
}

function isSnapshot(value: unknown): value is OverviewSnapshot {
  if (!isRecord(value) || !isTimestamp(value.asOf)) return false;
  const { crawl, dailyReport, rag } = value;
  return isRecord(crawl) && isCount(crawl.succeeded) && isCount(crawl.failed)
    && nullableTimestamp(crawl.latestCompletedAt)
    && (dailyReport === null || (
      isRecord(dailyReport) && typeof dailyReport.periodKey === "string"
      && /^\d{4}-\d{2}-\d{2}$/.test(dailyReport.periodKey)
      && nullableTimestamp(dailyReport.publishedAt)
    ))
    && (rag === null || (
      isRecord(rag) && typeof rag.status === "string" && Object.hasOwn(ragStatus, rag.status)
      && (rag.model === null || typeof rag.model === "string")
      && isTimestamp(rag.completedAt) && typeof rag.cacheReplay === "boolean"
    ));
}

export function fetchOperationsOverview(authorization: string | null) {
  return readOperations("overview", authorization, isSnapshot);
}
