const API_BASE_URL = process.env.API_BASE_URL ?? "http://core-api:8080";

export type AdminRead<T> =
  | { state: "ready"; snapshot: T }
  | { state: "forbidden" | "unavailable" };

export async function readOperations<T>(
  view: "overview" | "rag-profile",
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
