import { readResponse } from "@/lib/public-read";

import { readSavedAnswer } from "@/lib/saved-answer";

/**
 * One stored conversation, by id.
 *
 * Same reason as the sibling route: ai-service is only reachable inside the
 * Compose network, so the browser talks to Next and Next talks to it.
 *
 * Unlike `POST /api/ask` this costs nothing upstream — it replays a row — so it
 * is not rate limited. A permalink that refused the person it was shared with
 * would not be a permalink.
 */

export const dynamic = "force-dynamic";

export async function GET(_request: Request, context: { params: Promise<{ id: string }> }) {
  const { id } = await context.params;

  return readResponse(readSavedAnswer(id));
}
