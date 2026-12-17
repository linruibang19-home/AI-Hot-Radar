import { record, records } from "./public-read";

export interface Starter {
  question: string;
  source: string;
  category: string;
  publishedOn: string;
}

export function starterResponse(body: unknown): body is { starters: Starter[] } {
  return record(body) && records(body.starters) && body.starters.length <= 12 &&
    body.starters.every(row =>
      typeof row.question === "string" && row.question.length > 0 && row.question.length <= 300 &&
      typeof row.source === "string" && typeof row.category === "string" &&
      typeof row.publishedOn === "string" && /^\d{4}-\d{2}-\d{2}$/.test(row.publishedOn));
}
