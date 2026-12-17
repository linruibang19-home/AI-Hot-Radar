import type { AnswerPayload } from "@/components/AskPanel";
import { readJson, record, records } from "./public-read";

type Row = Record<string, unknown>;

export function savedAnswer(value: unknown): value is Row & AnswerPayload {
  return record(value) && typeof value.answerMarkdown === "string" && typeof value.refused === "boolean"
    && (value.question == null || typeof value.question === "string")
    && (value.refusalReason == null || typeof value.refusalReason === "string")
    && (value.considered == null || records(value.considered))
    && records(value.citations) && Array.isArray(value.limitations)
    && value.citations.every((citation) => typeof citation.number === "number" && typeof citation.title === "string")
    && value.limitations.every((line) => typeof line === "string")
    && (value.trace == null || records(value.trace));
}

// Only fields rendered by the public history and citation views cross the server boundary.
// The upstream stores additional diagnostics with each turn, including cache fingerprints.
function fields(row: Row, names: string) {
  return Object.fromEntries(names.split(" ").filter((key) => Object.hasOwn(row, key)
    && (row[key] == null || ["string", "boolean", "number"].includes(typeof row[key])))
    .map((key) => [key, row[key]]));
}

function numbers(row: unknown) {
  if (!record(row)) return undefined;
  return Object.fromEntries(Object.entries(row).filter(([, value]) => typeof value === "number"));
}

function strings(value: unknown) {
  return Array.isArray(value) ? value.filter((item) => typeof item === "string") : undefined;
}

export function publicAnswer(row: Row) {
  const plan = record(row.plan) ? row.plan : null;
  const range = plan && record(plan.time_range) ? plan.time_range : null;
  const metrics = record(row.metrics) ? row.metrics : null;
  const citation = "itemId title sourceName sourceTier publishedAt observedAt";
  return {
    ...fields(row, "queryId question conversationId answerMarkdown askedAt refused refusalReason kind rewrittenQuestion model weakRetrieval"),
    limitations: strings(row.limitations),
    citations: records(row.citations) ? row.citations.map((entry) =>
      fields(entry, citation + " number claim url storySlug independentSources supportScore excerpt")) : [],
    considered: records(row.considered) ? row.considered.map((entry) => fields(entry, citation)) : [],
    trace: records(row.trace) ? row.trace.map((entry) => ({
      ...fields(entry, "chunkId itemId title sourceName sourceTier denseRank denseScore sparseRank sparseScore channels fusedRank fusedScore rerankRank rerankScore finalRank outcome excerpt"),
      boosts: strings(entry.boosts) ?? [],
    })) : undefined,
    plan: plan && {
      ...fields(plan, "query_type asked_at freshness_required"),
      time_range: range && {
        calendar: record(range.calendar) ? fields(range.calendar, "from to text wholeDays") : undefined,
      },
    },
    metrics: metrics && {
      ...fields(metrics, "total_ms refusal_cause evidence support_dropped fused retrieval_confidence prompt_version model_config_version"),
      channels: numbers(metrics.channels),
      stages_ms: numbers(metrics.stages_ms),
      numeric_audit: record(metrics.numeric_audit) ? fields(metrics.numeric_audit, "status changed") : undefined,
      aliases: strings(metrics.aliases),
      degraded: strings(metrics.degraded),
      selection: record(metrics.selection) ? fields(metrics.selection, "distinct_sources source_capped") : undefined,
      cache: record(metrics.cache) ? fields(metrics.cache, "outcome similarity replayOf bypassed lookup_ms embedding") : undefined,
    },
  };
}

export async function historyRequest(base: string, params: URLSearchParams) {
  const thread = params.get("conversation");
  if (!thread && params.get("threads")) {
    const body = await readJson<{ threads: Row[] }>(`${base}/rag/threads`, (value) =>
      record(value) && records(value.threads) && value.threads.every((row) =>
        typeof row.conversationId === "string" && typeof row.title === "string"
        && Number.isSafeInteger(row.turns) && (row.lastAskedAt == null || typeof row.lastAskedAt === "string"),
      ),
    );
    return { threads: body.threads.map((row) => fields(row, "conversationId title turns lastAskedAt")) };
  }
  const key = thread ? "turns" : "conversations";
  const path = thread ? "conversations/" + encodeURIComponent(thread) : "history";
  const body = await readJson<Record<string, Row[]>>(`${base}/rag/${path}`,
    (value) => record(value) && records(value[key]) && value[key].every(savedAnswer), !!thread);
  return { [key]: body[key].map(publicAnswer) };
}
