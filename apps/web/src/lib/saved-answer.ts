import type { AnswerPayload } from "@/components/AskPanel";
import { publicAnswer, savedAnswer } from "./ask-history";
import { nullableDetail, readJson, ReadError } from "./public-read";

const AI_SERVICE_URL = process.env.AI_SERVICE_URL ?? "http://ai-service:8000";

export async function readSavedAnswer(id: string): Promise<AnswerPayload> {
  const row = await readJson<Record<string, unknown>>(
    `${AI_SERVICE_URL}/rag/query/${encodeURIComponent(id)}`, savedAnswer, true,
  );
  const projected = publicAnswer(row);
  if (!savedAnswer(projected)) throw new ReadError("unavailable");
  return projected;
}

export function loadSavedAnswer(id: string) {
  return nullableDetail(readSavedAnswer(id));
}
