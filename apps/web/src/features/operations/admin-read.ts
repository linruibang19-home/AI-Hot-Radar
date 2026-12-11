const API_BASE_URL = process.env.API_BASE_URL ?? "http://core-api:8080";

export type AdminRead<T> =
  | { state: "ready"; snapshot: T }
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

async function readOperations<T>(
  view: View,
  viewer: string,
  validate: (value: unknown) => value is T,
): Promise<AdminRead<T>> {
  try {
    const response = await fetch(`${API_BASE_URL}/api/v1/admin/operations/${view}`, {
      headers: { Authorization: `Bearer ${viewer}` },
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.timeout(4000),
    });
    if (response.ok) {
      const snapshot: unknown = await response.json();
      if (validate(snapshot)) return { state: "ready", snapshot };
    }
  } catch {
    return { state: "unavailable" };
  }
  return { state: "unavailable" };
}

export function operationsReader<T>(view: View, validate: (value: unknown) => value is T) {
  let cached: { viewer: string; expiresAt: number; result: Promise<AdminRead<T>> } | undefined;
  return async (): Promise<AdminRead<T>> => {
    const viewer = process.env.AHR_ADMIN_VIEWER_TOKEN?.trim();
    if (!viewer) return { state: "unavailable" };
    if (cached?.viewer === viewer && Date.now() < cached.expiresAt) return cached.result;

    const entry = { viewer, expiresAt: Infinity, result: readOperations(view, viewer, validate) };
    cached = entry;
    const result = await entry.result;
    entry.expiresAt = Date.now() + (result.state === "ready" ? 30_000 : 5_000);
    return result;
  };
}
