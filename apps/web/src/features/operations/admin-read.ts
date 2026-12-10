const API_BASE_URL = process.env.API_BASE_URL ?? "http://core-api:8080";

export type AdminRead<T> =
  | { state: "ready"; snapshot: T }
  | { state: "forbidden" | "unavailable" };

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

export async function readOperations<T>(
  view: "overview" | "rag-profile" | "models" | "sources",
  authorization: string | null,
  validate: (value: unknown) => value is T,
): Promise<AdminRead<T>> {
  if (!authorization?.startsWith("Bearer ") || !authorization.slice(7).trim()) {
    return { state: "forbidden" };
  }
  try {
    const response = await fetch(`${API_BASE_URL}/api/v1/admin/operations/${view}`, {
      headers: { Authorization: authorization },
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.timeout(4000),
    });
    if (response.status === 401 || response.status === 403) return { state: "forbidden" };
    if (response.ok) {
      const snapshot: unknown = await response.json();
      if (validate(snapshot)) return { state: "ready", snapshot };
    }
  } catch {
    return { state: "unavailable" };
  }
  return { state: "unavailable" };
}
