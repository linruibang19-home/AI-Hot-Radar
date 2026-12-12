const API_BASE_URL = process.env.API_BASE_URL ?? "http://core-api:8080";

export type AdminRead<T> =
  | { state: "ready" | "stale"; snapshot: T }
  | { state: "unavailable" };

export function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value && typeof value === "object" && !Array.isArray(value));
}

export function isTimestamp(value: unknown): value is string {
  return typeof value === "string" && /(?:Z|[+-]\d{2}:\d{2})$/.test(value)
    && Number.isFinite(Date.parse(value));
}

export function isCount(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

type View = "overview" | "rag-profile" | "models" | "sources";
type ReadAttempt<T> =
  | { state: "ready"; snapshot: T }
  | { state: "unavailable"; transient: boolean };

async function readOperations<T>(
  view: View,
  viewer: string,
  validate: (value: unknown) => value is T,
): Promise<ReadAttempt<T>> {
  const signal = AbortSignal.timeout(4000);
  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}/api/v1/admin/operations/${view}`, {
      headers: { Authorization: `Bearer ${viewer}` },
      cache: "no-store",
      redirect: view === "sources" ? "manual" : "error",
      signal,
    });
  } catch {
    return { state: "unavailable", transient: true };
  }
  if (!response.ok) {
    const { status } = response;
    return { state: "unavailable", transient: status === 408 || status === 429 || status >= 500 };
  }
  try {
    const snapshot: unknown = await response.json();
    if (validate(snapshot)) return { state: "ready", snapshot };
  } catch {
    return { state: "unavailable", transient: signal.aborted };
  }
  return { state: "unavailable", transient: false };
}

export function operationsReader<T>(
  view: View,
  validate: (value: unknown) => value is T,
  { retainLastSuccess = false } = {},
) {
  type CacheEntry = { viewer: string; expiresAt: number; result: Promise<AdminRead<T>> };
  let cached: CacheEntry | undefined;
  let lastSuccess: T | undefined;

  async function read({ retry = false } = {}): Promise<AdminRead<T>> {
    const viewer = process.env.AHR_ADMIN_VIEWER_TOKEN?.trim();
    if (cached?.viewer !== viewer || !viewer) {
      cached = undefined;
      lastSuccess = undefined;
    }
    if (!viewer) return { state: "unavailable" };

    if (cached && Date.now() < cached.expiresAt) {
      const previous = cached;
      if (!retry) return previous.result;
      const result = await previous.result;
      if (result.state === "ready") return result;
      // Leave the fallback visible during the failure cache's cooldown.
      const delay = previous.expiresAt - Date.now();
      if (delay > 0) await new Promise((resolve) => setTimeout(resolve, delay));
      return read();
    }

    const entry: CacheEntry = {
      viewer,
      expiresAt: Infinity,
      result: readOperations(view, viewer, validate).then<AdminRead<T>>((attempt) => {
        entry.expiresAt = Date.now() + (attempt.state === "ready" ? 30_000 : 5_000);
        if (cached !== entry || process.env.AHR_ADMIN_VIEWER_TOKEN?.trim() !== viewer) {
          return { state: "unavailable" };
        }
        if (attempt.state === "ready") {
          if (retainLastSuccess) lastSuccess = attempt.snapshot;
          return attempt;
        }
        if (!attempt.transient) lastSuccess = undefined;
        if (lastSuccess !== undefined) return { state: "stale", snapshot: lastSuccess };
        return { state: "unavailable" };
      }),
    };
    cached = entry;
    return entry.result;
  }
  return read;
}
