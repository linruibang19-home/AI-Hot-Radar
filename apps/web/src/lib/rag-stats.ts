import { readJson } from "./public-read";

const AI_SERVICE_URL = process.env.AI_SERVICE_URL ?? "http://ai-service:8000";

export function fetchRagStats<T>(validate: (body: unknown) => boolean) {
  return readJson<T>(`${AI_SERVICE_URL}/rag/stats?days=30`, validate);
}
