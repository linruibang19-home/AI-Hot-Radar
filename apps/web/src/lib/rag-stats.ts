const AI_SERVICE_URL = process.env.AI_SERVICE_URL ?? "http://ai-service:8000";

export function fetchRagStats(): Promise<Response> {
  return fetch(`${AI_SERVICE_URL}/rag/stats?days=30`, {
    cache: "no-store",
  });
}
