import { readOperations } from "./admin-read";
import type { ModelProfile } from "./status";

const fields = {
  release: /^(?!0{40}$)[0-9a-f]{40}$/,
  generator: /\S/,
  generationConfig: /^[0-9a-f]{64}$/,
  prompt: /\S/,
  retrieval: /^[0-9a-f]{64}$/,
};

function isProfile(value: unknown): value is ModelProfile {
  if (!value || typeof value !== "object" || Array.isArray(value)) return false;
  const profile = value as Record<string, unknown>;
  return Object.entries(fields).every(([field, pattern]) => {
    const fieldValue = profile[field];
    return fieldValue === null || (typeof fieldValue === "string" && pattern.test(fieldValue));
  });
}

export function fetchRagProfile(authorization: string | null) {
  return readOperations("rag-profile", authorization, isProfile);
}
