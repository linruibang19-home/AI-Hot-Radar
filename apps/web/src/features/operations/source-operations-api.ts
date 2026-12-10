import { isCount, isRecord, isTimestamp, readOperations } from "./admin-read";
import type { Tone } from "./status";

export const runtimeLabels = {
  ACTIVE: { label: "运行中", tone: "healthy" },
  CONFIGURED: { label: "待采集", tone: "neutral" },
  PROBING: { label: "观察中", tone: "warning" },
  METADATA_ONLY: { label: "仅元数据", tone: "warning" },
  RATE_LIMITED: { label: "已限流", tone: "warning" },
  DEGRADED: { label: "采集异常", tone: "warning" },
  QUARANTINED: { label: "已隔离", tone: "danger" },
  DISABLED: { label: "运行已停用", tone: "neutral" },
} as const satisfies Record<string, { label: string; tone: Tone }>;

type Poll = {
  finishedAt: string;
  status: "SUCCESS" | "FAILED";
  discovered: number;
  persisted: number;
  accepted: number;
  rejected: number;
  httpStatus: number | null;
  errorCode: string | null;
};

export type SourceObservation = {
  id: string;
  name: string;
  organization: string;
  priority: string;
  profile: string;
  runtimeState: keyof typeof runtimeLabels;
  configuredEnabled: boolean;
  operatorEnabled: boolean | null;
  effectiveEnabled: boolean;
  lastSuccessAt: string | null;
  latestRun: Poll | null;
  fulltext24h: { accepted: number; metadataOnly: number; rejected: number };
};

export type SourceOperations = { asOf: string; sources: SourceObservation[] };

function isPoll(value: unknown): value is Poll {
  return isRecord(value) && isTimestamp(value.finishedAt)
    && (value.status === "SUCCESS" || value.status === "FAILED")
    && [value.discovered, value.persisted, value.accepted, value.rejected].every(isCount)
    && (value.httpStatus === null || isCount(value.httpStatus))
    && (value.errorCode === null || typeof value.errorCode === "string");
}

function isSource(value: unknown): value is SourceObservation {
  if (!isRecord(value)) return false;
  const { runtimeState, fulltext24h } = value;
  return [value.id, value.name, value.organization, value.priority, value.profile]
    .every((field) => typeof field === "string")
    && typeof runtimeState === "string" && Object.hasOwn(runtimeLabels, runtimeState)
    && typeof value.configuredEnabled === "boolean" && typeof value.effectiveEnabled === "boolean"
    && (value.operatorEnabled === null || typeof value.operatorEnabled === "boolean")
    && (value.lastSuccessAt === null || isTimestamp(value.lastSuccessAt))
    && (value.latestRun === null || isPoll(value.latestRun))
    && isRecord(fulltext24h) && [fulltext24h.accepted, fulltext24h.metadataOnly, fulltext24h.rejected].every(isCount);
}

export function fetchSourceOperations(authorization: string | null) {
  return readOperations("sources", authorization, (value): value is SourceOperations =>
    isRecord(value) && isTimestamp(value.asOf) && Array.isArray(value.sources) && value.sources.every(isSource));
}
