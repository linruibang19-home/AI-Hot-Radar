// The relay owns the single delivery outcome. A saved answer alone cannot say
// whether its reader disconnected, or the stream ended before the final frame.
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const RESULTS = new Set(["answered", "refused", "failed", "cached", "clarified"]);
const REASONS = new Set([
  "verified", "corpus_stats", "ambiguous_reference", "exact", "semantic", "generation_unavailable",
  "no_evidence", "insufficient_evidence", "dated_notice_unresolved", "missing_exact_release_evidence",
  "missing_followup_entity_evidence", "missing_daily_brief_evidence", "missing_model_release_evidence",
  "missing_verified_model_release", "all_citations_unsupported", "citation_target_mismatch",
  "all_sentences_uncited", "model_declined", "invariant_violation", "credential_policy",
]);

type Decision = {
  queryId?: string;
  metrics?: { execution?: { status?: string; reason?: string; candidate_count?: number } };
};

export function beginAttempt(request: Request) {
  const started = performance.now();
  const requestId = crypto.randomUUID();
  const group = request.headers.get("x-ahr-question-id") ?? "";
  const index = request.headers.get("x-ahr-attempt") ?? "";
  const linked = UUID.test(group);
  let finished = false;

  const cancel = () => finish("cancelled", "client_cancelled");
  function finish(status: string, reason: string, decision?: Decision) {
    if (finished) return;
    finished = true;
    request.signal.removeEventListener("abort", cancel);
    const count = decision?.metrics?.execution?.candidate_count;
    try {
      console.info(JSON.stringify({
        service: "web", operation: "rag.attempt", request_id: requestId,
        question_id: linked ? group : requestId,
        attempt: linked && /^[1-9]\d{0,5}$/.test(index) ? Number(index) : 1,
        status, reason, latency_ms: Math.round(performance.now() - started),
        rag_query_id: typeof decision?.queryId === "string" && UUID.test(decision.queryId)
          ? decision.queryId : undefined,
        candidate_count: typeof count === "number" && Number.isSafeInteger(count) && count >= 0
          ? count : undefined,
      }));
    } catch { /* A broken telemetry sink cannot change the response. */ }
  }

  function answer(decision: Decision) {
    if (!decision || typeof decision !== "object" || Array.isArray(decision)) {
      finish("interrupted", "invalid_answer");
      return;
    }
    const result = decision?.metrics?.execution;
    // During a rolling update, an older service can deliver a valid answer
    // without any execution metadata. Do not infer verification or zero hits.
    finish(result?.status && RESULTS.has(result.status) ? result.status : "delivered",
      result?.reason && REASONS.has(result.reason) ? result.reason : "unclassified", decision);
  }

  if (request.signal.aborted) cancel();
  else request.signal.addEventListener("abort", cancel, { once: true });

  function relay(body: ReadableStream<Uint8Array>) {
    const reader = body.getReader();
    const decoder = new TextDecoder();
    // Inspect a bounded copy of the current frame only. Always forward the
    // original bytes immediately, even when a UTF-8 character spans reads.
    const limit = 1024 * 1024;
    let tail = "";
    let skipped: "answer" | "error" | "other" | undefined;
    function observe(chunk: Uint8Array) {
      if (finished) return;
      const frames = (tail + decoder.decode(chunk, { stream: true })).split(/\r?\n\r?\n/);
      tail = frames.pop() ?? "";
      for (const frame of frames) {
        const event = skipped ?? /^event: (answer|error)$/m.exec(frame)?.[1];
        const oversized = skipped !== undefined || frame.length > limit;
        skipped = undefined;
        if (!event || event === "other") continue;
        if (oversized) {
          finish(event === "answer" ? "delivered" : "failed", "frame_too_large");
          break;
        }
        try {
          const payload = JSON.parse(/^data: (.+)$/m.exec(frame)?.[1] ?? "");
          if (event === "answer") answer(payload);
          else if (payload?.code === "timeout") finish("timeout", "upstream_timeout");
          else finish("failed", "stream_error");
        } catch {
          finish("interrupted", "invalid_answer");
        }
        tail = "";
        break;
      }
      if (tail.length > limit) {
        skipped ??= /^event: answer$/m.test(tail) ? "answer" : /^event: error$/m.test(tail) ? "error" : "other";
        tail = tail.slice(-3);
      }
    }

    return new ReadableStream<Uint8Array>({
      async pull(stream) {
        try {
          const { value, done } = await reader.read();
          if (done) {
            finish("interrupted", "unexpected_eof");
            stream.close();
          } else {
            observe(value);
            stream.enqueue(value);
          }
        } catch (error) {
          finish("interrupted", "stream_interrupted");
          stream.error(error);
        }
      },
      cancel(reason) {
        cancel();
        return reader.cancel(reason);
      },
    }, { highWaterMark: 0 });
  }

  return { requestId, finish, answer, relay };
}
