/** Shared semantics for read-only public requests. Never forward upstream error bodies. */
export class ReadError extends Error {
  constructor(readonly kind: "timeout" | "unavailable" | "missing") {
    super(kind);
  }
}

export function record(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === "object" && !Array.isArray(value);
}

export function records(value: unknown): value is Record<string, unknown>[] {
  return Array.isArray(value) && value.every(record);
}

export async function readJson<T>(
  url: string,
  valid: (value: unknown) => boolean,
  detail = false,
  cancel?: AbortSignal,
): Promise<T> {
  const budget = AbortSignal.timeout(8000);
  const signal = cancel ? AbortSignal.any([cancel, budget]) : budget;
  try {
    const response = await fetch(url, { cache: "no-store", signal, redirect: "error" });
    if (detail && response.status === 404) throw new ReadError("missing");
    if (response.status === 408 || response.status === 504) throw new ReadError("timeout");
    if (!response.ok) throw new ReadError("unavailable");
    const body: unknown = await response.json();
    if (!valid(body)) throw new ReadError("unavailable");
    return body as T;
  } catch (error) {
    if (error instanceof ReadError) throw error;
    if (budget.aborted || (error instanceof Error && error.name === "TimeoutError")) {
      throw new ReadError("timeout");
    }
    throw new ReadError("unavailable");
  }
}

// Only confirmed missing detail records should enter a Next.js notFound branch.
export async function nullableDetail<T>(request: Promise<T>): Promise<T | null> {
  try {
    return await request;
  } catch (error) {
    if (error instanceof ReadError && error.kind === "missing") return null;
    throw error;
  }
}

export async function readResponse(request: Promise<unknown>) {
  const headers = { "Cache-Control": "no-store" };
  try {
    return Response.json(await request, { headers });
  } catch (error) {
    const kind = error instanceof ReadError ? error.kind : "unavailable";
    const status = kind === "missing" ? 404 : kind === "timeout" ? 504 : 502;
    return Response.json({ error: status === 404 ? "not found" : kind }, { status, headers });
  }
}
