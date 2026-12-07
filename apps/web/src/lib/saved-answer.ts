const AI_SERVICE_URL = process.env.AI_SERVICE_URL ?? "http://ai-service:8000";

export function fetchSavedAnswer(id: string): Promise<Response> {
  return fetch(`${AI_SERVICE_URL}/rag/query/${encodeURIComponent(id)}`, {
    cache: "no-store",
  });
}
