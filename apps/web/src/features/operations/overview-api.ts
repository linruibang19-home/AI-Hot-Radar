import { isCount, isRecord, isTimestamp, operationsReader } from "./admin-read";

export const ragStatus = {
  ANSWERED: "已回答",
  REFUSED: "已拒答",
  FAILED: "问答失败",
  CLARIFICATION: "待澄清",
} as const;

export const backupStatus = {
  PASSED: "通过",
  FAILED: "失败",
  UNVERIFIED: "未校验",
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
  backup?: { backupAt: string | null; checksumStatus: keyof typeof backupStatus } | null;
};

function nullableTimestamp(value: unknown): boolean {
  return value === null || isTimestamp(value);
}

function isBackup(value: unknown) {
  if (value === undefined || value === null) return true;
  if (!isRecord(value) || typeof value.checksumStatus !== "string"
    || !Object.hasOwn(backupStatus, value.checksumStatus)) return false;
  return value.backupAt === null ? value.checksumStatus === "UNVERIFIED" : isTimestamp(value.backupAt);
}

function isSnapshot(value: unknown): value is OverviewSnapshot {
  if (!isRecord(value) || !isTimestamp(value.asOf)) return false;
  const { crawl, dailyReport, rag, backup } = value;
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
    )) && isBackup(backup);
}

export const fetchOperationsOverview = operationsReader("overview", isSnapshot, { retainLastSuccess: true });

// The API supplies the most recent completed turn, not a health probe or a count.
// Compare against the snapshot clock, never against a visitor's local clock.
export function recentTurn({ asOf, rag }: OverviewSnapshot): boolean {
  if (!rag) return false;
  const age = Date.parse(asOf) - Date.parse(rag.completedAt);
  return age >= 0 && age < 72 * 60 * 60 * 1000;
}
