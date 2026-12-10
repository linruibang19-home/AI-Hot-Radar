import { isRecord, readOperations } from "./admin-read";
import type { ModelProfile } from "./status";

const fields = {
  release: /^(?!0{40}$)[0-9a-f]{40}$/,
  generator: /\S/,
  generationConfig: /^[0-9a-f]{64}$/,
  prompt: /\S/,
  retrieval: /^[0-9a-f]{64}$/,
};

function isProfile(value: unknown): value is ModelProfile {
  if (!isRecord(value)) return false;
  return Object.entries(fields).every(([field, pattern]) => {
    const fieldValue = value[field];
    return fieldValue === null || (typeof fieldValue === "string" && pattern.test(fieldValue));
  });
}

export function fetchRagProfile(authorization: string | null) {
  return readOperations("rag-profile", authorization, isProfile);
}
