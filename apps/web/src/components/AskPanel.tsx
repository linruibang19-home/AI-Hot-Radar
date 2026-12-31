"use client";

import * as Dialog from "@radix-ui/react-dialog";
import { useCallback, useEffect, useId, useRef, useState } from "react";

import { AskStarters, RadarMark } from "@/components/AskStarters";
import { AnswerTrace, LiveProgress, CompletedProgress } from "@/components/AnswerTrace";
import { dayKey, formatDate } from "@/lib/datetime";
import { ReadError, readJson, record, records } from "@/lib/public-read";
import { savedAnswer } from "@/lib/ask-history";
import { followUpDraft } from "@/lib/reading-links";

/**
 * The saved transcript is append-only. In-flight requests live beside it.
 *
 * Two things here are not cosmetic. Citations are rendered from the server's
 * resolved list, never from anything the model wrote — a reference the model
 * invented is stripped upstream and cannot appear as a source. And a refusal is
 * shown as a refusal: the locked constraint is that model output is not a
 * trusted fact, so "the retrieved material does not answer this" has to be a
 * visible outcome rather than something padded into a plausible paragraph.
 */

interface Citation {
  number: number;
  itemId: string;
  claim: string;
  title: string;
  sourceName: string;
  url: string;
  publishedAt: string | null;
  observedAt?: string | null;
  sourceTier: string;
  storySlug: string | null;
  independentSources: number;
  /** Cross-encoder score of (claim, cited passage). Null means not scored —
      a reranker outage must not render as "unsupported". */
  supportScore?: number | null;
  /** The cited passage, verbatim from `content_chunk.body_text`. `claim` is
      what the model wrote; this is what it was supposed to write it from.
      Showing only the claim asks a reader to check the model against itself. */
  excerpt?: string;
}

const CITATION_SNIPPET_LENGTH = 120;

function citationSnippet(excerpt?: string) {
  const text = excerpt?.trim().replace(/\s+/g, " ") ?? "";
  const characters = Array.from(text);
  if (characters.length <= CITATION_SNIPPET_LENGTH) return text;
  return characters.slice(0, CITATION_SNIPPET_LENGTH).join("").trimEnd() + "…";
}

interface Considered {
  itemId: string;
  title: string;
  sourceName: string;
  sourceTier: string;
  publishedAt: string | null;
  observedAt?: string | null;
}

function evidenceDate(row: Pick<Citation, "publishedAt" | "observedAt">): string {
  const published = dayKey(row.publishedAt);
  if (published) return ` · 发布 ${published}`;
  const observed = dayKey(row.observedAt);
  return observed ? ` · 收录 ${observed}` : "";
}

export interface AnswerPayload {
  queryId?: string | null;
  askedAt?: string | null;
  question?: string;
  answerMarkdown: string;
  refused: boolean;
  refusalReason: string | null;
  limitations: string[];
  citations: Citation[];
  considered: Considered[];
  plan?: {
    query_type?: string;
    asked_at?: string;
    freshness_required?: boolean;
    time_range?: {
      calendar?: { from: string; to: string; text: string; wholeDays: boolean };
    } | null;
  } | null;
  /** Most citations failed the support check. Reported, never a refusal. */
  weakRetrieval?: boolean;
  /** "rag" or "corpus_stats" — the site answering about itself. */
  kind?: string;
  /** The generation model that wrote this answer. Present on a live answer;
      a stored one carries it in `metrics` instead. */
  model?: string;
  /** The thread this turn belongs to; the server mints it on the first turn. */
  conversationId?: string | null;
  /** What a follow-up was rewritten into, when it was. */
  rewrittenQuestion?: string | null;
  metrics?: {
    total_ms?: number;
    numeric_audit?: { status?: string; changed?: boolean };
    refusal_cause?: string;
    evidence?: number;
    degraded?: string[];
    /** Other names for the same vendor that the question was expanded to. */
    aliases?: string[];
    /** Distinct publishers behind the evidence, after the per-source cap. */
    selection?: { distinct_sources?: number; source_capped?: number };
    support_dropped?: number;
    cache?: { outcome?: string; similarity?: number | null; replayOf?: string };
    /** Candidates after RRF, before the rerank window. The funnel's first
        number, and the one the old two-panel layout printed as 「101 条候选」
        next to a table headed 「40 个候选」. */
    fused?: number;
    /** The cross-encoder's best absolute score — the only place in the pipeline
        where "is any of this actually relevant" survives. Everything upstream
        ranks: the channels are `LIMIT n`, RRF fuses on rank alone, and the
        boost pass min-max-normalises, so the worst candidate is always 0.0
        whether or not it is any good. `null` when the reranker was degraded:
        absent, not zero — nobody scored it. */
    retrieval_confidence?: number | null;
    /** How many each channel returned, before fusion deduplicated them.
        An open map, not `{dense, sparse}`: there is a third channel
        (`temporal` / `entity_temporal`) whenever the planner resolved a window,
        and typing only the two the panel happened to read is how it came to
        display 「双通道」 over a map that usually held three. */
    channels?: Record<string, number>;
    /** Which prompt template wrote this answer, and which model config served
        it. Both were recorded from the start and shown nowhere — so the only
        way to tell why a six-month-old answer reads differently from a fresh
        one was to guess. */
    prompt_version?: string;
    model_config_version?: string;
    /** Wall-clock per stage, measured server-side and stored with the answer.
        The client used to rebuild this from the SSE progress events, which a
        permalink never receives — so a shared answer showed a panel with no
        timings at all. Reading the stored copy makes live and permalink the
        same render. */
    stages_ms?: Record<string, number>;
  };
  /** Every candidate that entered the rerank window, with the rank it held in
      each channel and the reason it did or did not become evidence.
      Present on a live answer and on the permalink; the thread list still does
      not fetch it, because twenty threads would pull forty rows each to render
      something none of them shows. */
  trace?: TraceRow[];
  /** Client-side only: the progress this turn reported while it ran. Kept on
      the turn rather than in one shared slot, so an earlier answer's trace is
      still its own once the next question has been asked. */
  stages?: StageEvent[];
}

/** One thread in the conversation list. */
async function readTurns(id: string, signal: AbortSignal) {
  const { turns } = await readJson<{ turns: AnswerPayload[] }>(
    `/api/ask?conversation=${encodeURIComponent(id)}`,
    (body) => record(body) && records(body.turns) && body.turns.every(savedAnswer), true, signal,
  );
  return turns;
}

function historyMessage(error: unknown) {
  if (error instanceof ReadError && error.kind === "missing") return "这段对话不存在。";
  return error instanceof ReadError && error.kind === "timeout" ? "读取超时。" : "暂时无法读取。";
}

interface ThreadSummary {
  conversationId: string;
  title: string;
  turns: number;
  lastAskedAt: string | null;
}

/** One candidate's journey through the funnel. See `rag/trace.py`. */
export interface TraceRow {
  chunkId: string;
  itemId: string | null;
  title: string;
  sourceName: string;
  sourceTier: string;
  denseRank: number | null;
  denseScore: number | null;
  sparseRank: number | null;
  sparseScore: number | null;
  channels: string;
  boosts: string[];
  fusedRank: number | null;
  fusedScore: number | null;
  rerankRank: number | null;
  rerankScore: number | null;
  finalRank: number | null;
  outcome: string;
  excerpt: string;
}

/**
 * Groundedness, shown per citation.
 *
 * `rag_citation.support_score` was defined for this in V001 and was NULL for
 * every row until now: the offline evaluation computed it for 90 golden
 * questions and the live path never did. The reader looking at one answer had
 * no way to tell a well-supported citation from one in the tail.
 *
 * 0.30 is the threshold the evaluation reports against, reused deliberately —
 * a citation the page calls supported must be one the report counted.
 */
const SUPPORT_THRESHOLD = 0.3;

/**
 * Groundedness, as a mark rather than a number.
 *
 * This was 「支持度 0.42」 printed beside every source — a bare float that most
 * readers cannot calibrate, competing for attention with the title next to it.
 * The number is what an engineer wants and it is still one hover away; what a
 * reader needs is whether the check passed.
 */
function supportBadge(score: number | null | undefined) {
  // Not scored is not the same as unsupported, and must not look like it.
  if (score === null || score === undefined) return null;
  const supported = score >= SUPPORT_THRESHOLD;
  return (
    <span
      className={`support-dot ${supported ? "support-ok" : "support-weak"}`}
      title={`证据支持度 ${score.toFixed(3)}（交叉编码器对这条引用所配的一句论断 × 模型读到的上下文打分，阈值 ${SUPPORT_THRESHOLD}）`}
    >
      {supported ? "已核验" : "支持弱"}
    </span>
  );
}

/**
 * The evidence counts, folded into the disclosure they describe.
 *
 * These four numbers were their own block (「证据概览 · 4 条引用 · 4 家发布方
 * …」) directly above a disclosure headed 「引用来源 4 条」, which restated the
 * first of them, above a footer that restated the second under a third name.
 * A count belongs on the thing it counts.
 */
function sourcesSummary(citations: Citation[]) {
  const scored = citations.filter((citation) => citation.supportScore != null);
  const supported = scored.filter(
    (citation) => (citation.supportScore ?? 0) >= SUPPORT_THRESHOLD,
  ).length;
  const publishers = new Set(citations.map((citation) => citation.sourceName))
    .size;

  // 「来自」 rather than a bare count. The funnel below reports the evidence
  // set's source count, which is legitimately larger — ten passages from five
  // outlets can still yield four citations from four. Two bare numbers labelled
  // 家信源 read as a contradiction; naming what each one counts does not.
  const parts = [`${citations.length} 条`, `来自 ${publishers} 家信源`];
  if (scored.length > 0)
    parts.push(`${supported}/${scored.length} 通过支持度校验`);
  return parts.join(" · ");
}

const TIERS: Record<string, { label: string; className: string }> = {
  primary: { label: "一手", className: "tier-primary" },
  secondary: { label: "媒体", className: "tier-secondary" },
  expert: { label: "专家", className: "tier-expert" },
  community: { label: "社区", className: "tier-community" },
};

interface StageEvent {
  stage: string;
  ms?: number;
  found?: number;
  evidence?: number;
  time_range?: string | null;
  /** `cache` only: which layer answered. */
  outcome?: string;
  similarity?: number;
  finished?: boolean;
  status?: string;
  attempt?: number;
  started?: boolean;
}

type AskWindow = { from: string; to: string };
type AskRequest = {
  question: string;
  window?: AskWindow;
  attempt?: { group: string; index: number };
};
type AskError = {
  message: string;
  retry?: AskRequest;
  stopped?: boolean;
};

// Only an explicit retry inherits this group. A resubmitted draft is a new
// question, even when the wording and time range happen to match.
export function nextAskAttempt(question: string, window?: AskWindow, previous?: AskRequest["attempt"]) {
  const attempt = {
    group: previous?.group ?? crypto.randomUUID?.() ?? "",
    index: (previous?.index ?? 0) + 1,
  };
  return { question, window, attempt };
}

function windowLabel(window?: AskWindow) {
  if (!window) return "自动";
  return window.from === window.to ? window.from : `${window.from} 至 ${window.to}`;
}

/**
 * Render `[1]` inside the answer as a control that reaches its source.
 *
 * Until now the markers were plain text in a paragraph. The entire claim this
 * feature makes — every fact carries a source you can check — was therefore
 * something the reader had to take on trust and match up by eye. The server
 * already guarantees each number resolves to a real passage (`bind_citations`
 * strips the ones that do not), so the only missing piece was making that
 * guarantee reachable.
 */
function scrollBehavior(): ScrollBehavior {
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth";
}

function renderWithCitations(
  line: string,
  citations: Citation[],
  onFocus: (n: number, marker: HTMLButtonElement) => void,
  active: number | null,
  /** Scopes the marker ids to this turn, and lets the source list find the
      sentence that used it. Absent on the streamed draft, which has no
      citations and must not claim ids the verified answer will want. */
  turnKey?: string,
  seen?: Set<number>,
) {
  const byNumber = new Map(citations.map((c) => [c.number, c]));

  // `**bold**` as well as `[n]`. The prompt asks for markdown and the model
  // obliges, so without this the reader sees literal asterisks around the one
  // word the answer was emphasising — "确认共引发 **三起** 真实事件".
  return line.split(/(\[\d+\]|\*\*[^*]+\*\*)/g).map((part, index) => {
    const bold = /^\*\*([^*]+)\*\*$/.exec(part);
    if (bold) return <strong key={index}>{bold[1]}</strong>;

    const match = /^\[(\d+)\]$/.exec(part);
    if (!match) return <span key={index}>{part}</span>;

    const number = Number(match[1]);
    const citation = byNumber.get(number);
    // A marker with no matching citation should not have survived the server's
    // binding. If one does, show it as text rather than a dead control.
    if (!citation) return <span key={index}>{part}</span>;

    // Only the first occurrence of each number is addressable. A number used
    // three times would otherwise mint three identical ids, and the jump back
    // from the source list would land on whichever the browser found first.
    const first = seen !== undefined && !seen.has(number);
    if (first) seen.add(number);

    return (
      <button
        key={index}
        type="button"
        id={turnKey && first ? `mark-${turnKey}-${number}` : undefined}
        className={`cite-ref${active === number ? " is-active" : ""}`}
        onClick={(event) => onFocus(number, event.currentTarget)}
        aria-label={`查看来源 ${number}：${citation.title}`}
        aria-haspopup="dialog"
        aria-expanded={active === number}
      >
        {number}
      </button>
    );
  });
}

/**
 * The answer body, as blocks rather than as one paragraph per line.
 *
 * Every line used to become a `<p>`, so a markdown list rendered as a column of
 * identical paragraphs each starting with a stray hyphen — eleven of them, with
 * nothing marking which was the answer. The prompt now requires a lead
 * paragraph before any list (`rag-answer-v2`); this is the half that makes that
 * structure visible instead of flattening it back out.
 */
const bulletLine = /^[-*·]\s+(.*)$/;
const pointTitle = /^\*\*([^*]+)\*\*/;
const sectionHeading = /^#{1,6}\s+(.+)$/;

function renderAnswerBody(
  markdown: string,
  citations: Citation[],
  onFocus: (n: number, marker: HTMLButtonElement) => void,
  active: number | null,
  turnKey?: string,
) {
  const blocks: React.ReactNode[] = [];
  let bullets: string[] = [];
  let blockIndex = 0;
  // Shared across every block, so "first occurrence" means first in the whole
  // answer rather than first in each paragraph.
  const seen = new Set<number>();

  const flush = () => {
    if (!bullets.length) return;
    const items = bullets;
    bullets = [];
    const block = String(blockIndex++);
    blocks.push(
      <ul key={block} className="ask-points">
        {items.map((item, index) => {
          const titled = pointTitle.test(item);
          return (
            <li key={index} className={titled ? "ask-point-title" : undefined} tabIndex={titled ? -1 : undefined}>
              {renderWithCitations(item, citations, onFocus, active, turnKey, seen)}
            </li>
          );
        })}
      </ul>,
    );
  };

  for (const raw of markdown.split("\n")) {
    const line = raw.trim();
    if (!line) {
      flush();
      continue;
    }

    const bullet = bulletLine.exec(line);
    if (bullet) {
      bullets.push(bullet[1]);
      continue;
    }

    flush();
    const heading = sectionHeading.exec(line);
    if (heading) {
      blocks.push(
        <h3 className="ask-section-title" tabIndex={-1} key={blockIndex++}>
          {renderWithCitations(heading[1], citations, onFocus, active, turnKey, seen)}
        </h3>,
      );
      continue;
    }

    // The first prose block is the conclusion the prompt asks for. Marking it
    // is the whole point: a reader who stops after one paragraph should have
    // the answer.
    const block = String(blockIndex++);
    blocks.push(
      <p key={block} className={block === "0" ? "ask-lead" : undefined}>
        {renderWithCitations(line, citations, onFocus, active, turnKey, seen)}
      </p>,
    );
  }
  flush();
  return blocks;
}

/**
 * One completed exchange: what was asked, and what came back with it.
 *
 * The citation selection belongs to the active turn so changing rounds closes
 * its panel and removes its markers.
 */
function ChatTurn({
  turn,
  index,
  isLatest,
  onEditQuestion,
  children,
}: {
  turn: AnswerPayload;
  index: number;
  isLatest: boolean;
  onEditQuestion?: () => void;
  /** The editable time window, on the newest turn only — re-asking is about
      what to do next, not about editing something already answered. */
  children?: React.ReactNode;
}) {
  const [citation, setCitation] = useState<Citation | null>(null);
  const [copyLabel, setCopyLabel] = useState("复制");
  const activeCite = citation?.number ?? null;
  const citationTier = citation && TIERS[citation.sourceTier];
  const citationTrigger = useRef<HTMLButtonElement>(null);
  const key = turn.queryId ?? `t${index}`;

  function focusCitation(number: number, marker: HTMLButtonElement) {
    const selected = turn.citations.find((row) => row.number === number);
    if (!selected) return;
    citationTrigger.current = marker;
    setCitation(selected);
  }

  const range = turn.plan?.time_range;
  const limitations = turn.limitations;
  const generationFailed = turn.metrics?.refusal_cause === "generation_unavailable";
  const headings: string[] = [];
  const topics: string[] = [];
  if (!turn.refused && !generationFailed && turn.kind !== "clarification") {
    for (const raw of turn.answerMarkdown.split("\n")) {
      const line = raw.trim();
      const heading = sectionHeading.exec(line);
      if (heading) headings.push(heading[1]);
      const point = pointTitle.exec(bulletLine.exec(line)?.[1] ?? "");
      if (point) topics.push(point[1]);
    }
  }
  // News digests may have bold product names instead of section headings.
  const usePoints = headings.length < 2;
  const outline = (usePoints ? topics : headings).map(title => title.replace(/\*\*|\[\d+\]/g, "").trim());

  return (
    <article className={`chat-turn${isLatest ? " is-latest" : ""}`}>
      {outline.length >= 2 && (
        <nav className="answer-index" aria-label="本轮目录">
          <h3>本轮目录</h3>
          {outline.map((label, i) => (
            <button key={i} type="button" onClick={event => {
              const section = event.currentTarget.closest("article")?.querySelectorAll<HTMLElement>(usePoints ? ".ask-point-title" : ".ask-section-title")[i];
              section?.focus({ preventScroll: true });
              section?.scrollIntoView({ block: "start", behavior: scrollBehavior() });
            }}>{label || `第 ${i + 1} 节`}</button>
          ))}
        </nav>
      )}
      <header className="chat-ask">
        <h2 className="chat-question">{turn.question}</h2>
        {turn.askedAt && <time className="chat-time" dateTime={turn.askedAt}>提问于 {formatDate(turn.askedAt)}</time>}
        {turn.kind !== "clarification" && turn.plan && (
          <div className="ask-plan">
            <span className="ask-plan-range">
              {range && turn.plan.freshness_required === false ? "时间参考" : "检索范围"}
              {" · "}
              {range ? range.calendar?.text ?? "时间范围未知" : "全部时间"}
            </span>
            {children}
          </div>
        )}
        {onEditQuestion && !turn.refused && (
          <button className="chat-secondary" type="button" onClick={onEditQuestion}>编辑问题</button>
        )}
      </header>
      <CompletedProgress turn={turn} />
      <div className="chat-reply">
        <div className="ask-answer">
          <div className="reply-head">
            <h3>{turn.kind === "clarification" ? "需要确认" : turn.refused ? "回答说明" : "回答"}</h3>
            {!turn.refused && turn.kind !== "clarification" && (
              <>
                {turn.citations.length > 0 && !turn.weakRetrieval &&
                  turn.citations.every(c => (c.supportScore ?? 0) >= SUPPORT_THRESHOLD) &&
                  <span>{turn.citations.length} 条引用已核验</span>}
                <button type="button" className="chat-secondary" onClick={async () => {
                  try {
                    await navigator.clipboard.writeText([turn.answerMarkdown, ...turn.citations.map(
                      c => "[" + c.number + "] " + c.title + " " + c.url,
                    )].join("\n"));
                    setCopyLabel("已复制");
                  } catch {
                    setCopyLabel("复制失败，请手动选择");
                  }
                }}>{copyLabel}</button>
              </>
            )}
          </div>
          {/* The site answering about itself. Marked rather than blended in: it
              has no citations by construction, and a reader who has been told
              every fact carries a source should be able to see why this one
              does not instead of assuming they were lost. */}
          {turn.kind === "corpus_stats" && (
            <p className="ask-kind" role="status">
              这是<strong>本站运行数据</strong>
              ，直接来自数据库计数，不是检索结果，因此没有引用来源。
            </p>
          )}

          {/* Most of this answer's citations failed the support check. The
              signal existed and was spent on a line of small print identical to
              every other note — while the answer it belonged to stated that
              智谱 had released nothing, over a window holding three Zhipu items. */}
          {!turn.refused && turn.weakRetrieval && (
            <p className="ask-weak" role="status">
              这次检索的证据大多没通过支持度校验
              {turn.metrics?.support_dropped
                ? `（移除了 ${turn.metrics.support_dropped} 条引用）`
                : null}
              ，下面的结论可信度偏低，建议换个说法再问一次或放宽时间范围。
            </p>
          )}

          {turn.kind === "clarification" ? (
            <p className="ask-kind" role="status">{turn.answerMarkdown}</p>
          ) : generationFailed ? (
            <p className="ask-kind" role="status">生成服务暂时不可用，请重新提问。</p>
          ) : turn.refused ? (
            <div className="ask-refusal">
              <strong>证据不足</strong>
              <p>{turn.refusalReason || "站内原文不足以确认答案。"}</p>
              {(limitations.length > 0 || turn.considered?.length > 0) && (
                <details className="ask-evidence-notes">
                  <summary>查看核验说明</summary>
                  {limitations.length > 0 && (
                    <ul className="ask-limitations">
                      {limitations.map((limitation) => <li key={limitation}>{limitation}</li>)}
                    </ul>
                  )}
                  {turn.considered?.length > 0 && (
                    <ul className="ask-limitations">
                      {turn.considered.slice(0, 5).map((row) => (
                        <li key={row.itemId}>
                          <a href={`/items/${row.itemId}`}>{row.title}</a>
                          <span className="ask-source-meta"> · {row.sourceName}{evidenceDate(row)}</span>
                        </li>
                      ))}
                    </ul>
                  )}
                </details>
              )}
              {onEditQuestion && (
                <button type="button" className="ask-edit-question" onClick={onEditQuestion}>
                  修改问题
                </button>
              )}
            </div>
          ) : (
            <div className="ask-body">
              {renderAnswerBody(
                turn.answerMarkdown,
                turn.citations,
                focusCitation,
                activeCite,
                key,
              )}
            </div>
          )}

          {!turn.refused && limitations.length > 0 && (
            <div className="ask-answer-limits">
              <strong>待核实</strong>
              <ul className="ask-limitations">
                {limitations.map((limitation) => <li key={limitation}>{limitation}</li>)}
              </ul>
            </div>
          )}

          <Dialog.Root
            open={citation !== null}
            onOpenChange={(open) => {
              if (!open) setCitation(null);
            }}
          >
            <Dialog.Portal>
              <Dialog.Overlay className="ask-citation-overlay" />
              <Dialog.Content
                className="ask-citation-preview"
                onCloseAutoFocus={(event) => {
                  // Each turn can contain several markers for one citation.
                  event.preventDefault();
                  citationTrigger.current?.focus({ preventScroll: true });
                }}
              >
                {citation && (
                  <>
                    <div className="ask-citation-preview-head">
                      <Dialog.Title className="ask-citation-title">{citation.title}</Dialog.Title>
                      <Dialog.Close className="ask-citation-close">关闭</Dialog.Close>
                    </div>
                    <Dialog.Description className="ask-source-meta">
                      {citation.sourceName}{evidenceDate(citation)}
                    </Dialog.Description>
                    <div className="ask-citation-badges">
                      {citationTier && (
                        <span className={`tier-badge ${citationTier.className}`}>
                          {citationTier.label}
                        </span>
                      )}
                      {supportBadge(citation.supportScore)}
                      {citation.independentSources > 1 && (citation.storySlug ? (
                        <a
                          className="corroboration-badge"
                          href={`/stories/${encodeURIComponent(citation.storySlug)}`}
                        >
                          {citation.independentSources} 家独立信源 · 查看事件
                        </a>
                      ) : <span className="corroboration-badge">{citation.independentSources} 家独立信源</span>)}
                    </div>
                    {citation.excerpt && (
                      <blockquote className="ask-source-excerpt">{citation.excerpt}</blockquote>
                    )}
                    {citation.claim && (
                      <p className="ask-source-claim">本文据此写道：{citation.claim}</p>
                    )}
                    <div className="ask-citation-links">
                      <a className="ask-citation-item" href={`/items/${citation.itemId}`}>站内详情</a>
                      <a className="ask-citation-original" href={citation.url} target="_blank" rel="noopener noreferrer">
                        阅读原文 ↗
                      </a>
                    </div>
                  </>
                )}
              </Dialog.Content>
            </Dialog.Portal>
          </Dialog.Root>

          {turn.citations.length > 0 && (
            <details className="ask-sources" id={`sources-${key}`}>
              <summary className="ask-sources-title">
                引用来源
                <span className="ask-sources-count">
                  {sourcesSummary(turn.citations)}
                </span>
              </summary>
              <ol className="ask-source-list">
                {turn.citations.map((citation) => {
                  const snippet = citationSnippet(citation.excerpt);
                  return (
                    <li
                      key={citation.number}
                      id={`cite-${key}-${citation.number}`}
                      className={`ask-source${activeCite === citation.number ? " is-active" : ""}`}
                    >
                      <button
                        type="button"
                        className="ask-source-no"
                        onClick={() => {
                          const marker = document.getElementById(`mark-${key}-${citation.number}`);
                          marker?.focus({ preventScroll: true });
                          marker?.scrollIntoView({ behavior: scrollBehavior(), block: "center" });
                        }}
                        aria-label={`返回答案中的引用 ${citation.number}`}
                      >
                        [{citation.number}]
                      </button>
                      <div className="ask-source-content">
                        <button
                          type="button"
                          className="ask-source-title"
                          aria-haspopup="dialog"
                          aria-expanded={activeCite === citation.number}
                          onClick={(event) => focusCitation(citation.number, event.currentTarget)}
                        >
                          {citation.title}
                          <span aria-hidden="true" className="ask-source-arrow">›</span>
                        </button>
                        <div className="ask-source-meta">
                          {citation.sourceName}{evidenceDate(citation)}
                        </div>
                        {snippet && <p className="ask-source-snippet">{snippet}</p>}
                      </div>
                    </li>
                  );
                })}
              </ol>
            </details>
          )}
          {turn.kind !== "clarification" && (
            <div className="ask-note-trace">
              <AnswerTrace turn={turn} />
            </div>
          )}
        </div>
      </div>
      {turn.citations.length > 0 && (
        <aside className="source-index" aria-label="本轮原文索引">
          <h3>引用原文 <span>{turn.citations.length}</span></h3>
          {turn.citations.map((row) => (
            <button key={row.number} type="button" aria-haspopup="dialog"
              aria-label={`查看原文段落 ${row.number} · ${row.sourceName}`}
              onClick={(event) => focusCitation(row.number, event.currentTarget)}>
              <span>{row.number}</span>
              <span>
                <small>{row.sourceName} {TIERS[row.sourceTier]?.label} {row.publishedAt && dayKey(row.publishedAt)?.slice(5)}</small>
                <b>{row.title}</b>
                {row.excerpt && <span className="source-preview">{citationSnippet(row.excerpt)}</span>}
              </span>
            </button>
          ))}
        </aside>
      )}
    </article>
  );
}

/**
 * @param initial A stored turn to open with. The permalink page passes the row
 * it rendered on the server, so the shared link and the live conversation are
 * the same component rather than two renderers that can drift apart — and
 * because that row now carries its `conversationId`, a shared answer is
 * somewhere a reader can keep asking from rather than a dead end.
 */
export function AskPanel({ initial }: { initial?: AnswerPayload } = {}) {
  const [draft, setDraft] = useState<AskRequest>({ question: "" });
  const [turns, setTurns] = useState<AnswerPayload[]>(initial ? [initial] : []);
  const [selectedTurn, setSelectedTurn] = useState<number | null>(null);
  const [pending, setPending] = useState<(AskRequest & { startedAt: number }) | null>(null);
  const loading = pending !== null;
  const [error, setError] = useState<AskError | null>(null);
  const [stages, setStages] = useState<StageEvent[]>([]);
  // Provisional text while the server validates numbers and assembles the final
  // answer and its citations. A disconnected turn leaves no partial answer.
  const [streamed, setStreamed] = useState("");
  const [threads, setThreads] = useState<ThreadSummary[]>([]);
  const [listStatus, setListStatus] = useState<"loading" | "ready" | "timeout" | "unavailable">("loading");
  const [threadFailure, setThreadFailure] = useState<{ id: string; message: string } | null>(null);
  const listRequest = useRef<AbortController | null>(null);
  const [answerWindowDraft, setAnswerWindowDraft] = useState<AskWindow | null>(null);
  const [rangeEditor, setRangeEditor] = useState<AskWindow | null>(null);
  const rangeEditorId = useId();
  const [conversationId, setConversationId] = useState<string | null>(
    initial?.conversationId ?? null,
  );
  // Follow-ups this answer's own sources could support. Fetched after it
  // renders, so the answer is never slower for them.
  const [suggestions, setSuggestions] = useState<string[]>([]);

  const [filter, setFilter] = useState("");
  const [historyOpen, setHistoryOpen] = useState(false);
  const fromReading = useRef(false);
  const reading = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);
  const conversationRequest = useRef<AbortController | null>(null);

  const beginRequest = useCallback(() => {
    conversationRequest.current?.abort();
    setThreadFailure(null);
    const controller = new AbortController();
    conversationRequest.current = controller;
    return controller;
  }, []);

  useEffect(() => () => conversationRequest.current?.abort(), []);

  const loadThreads = useCallback(() => {
    listRequest.current?.abort();
    const controller = new AbortController();
    listRequest.current = controller;
    setListStatus("loading");
    void readJson<{ threads: ThreadSummary[] }>("/api/ask?threads=1",
      (body) => record(body) && records(body.threads), false, controller.signal)
      .then(({ threads }) => {
        if (controller.signal.aborted) return;
        setThreads(threads);
        setListStatus("ready");
      })
      .catch((error) => {
        if (controller.signal.aborted) return;
        setListStatus(error instanceof ReadError && error.kind === "timeout" ? "timeout" : "unavailable");
      });
  }, []);

  // Restore the thread this browser was in the middle of. Without it a reload
  // dropped the conversation and left the reader looking at the site's shared
  // history instead of their own — the two were being served by one route.
  useEffect(() => {
    if (initial || fromReading.current) return;
    const question = followUpDraft(window.location.search);
    if (question) {
      // A story is a new topic, never a follow-up inside an unrelated saved thread.
      fromReading.current = true;
      setDraft({ question });
      window.history.replaceState(window.history.state, "", window.location.pathname);
      inputRef.current?.focus({ preventScroll: true });
      return;
    }
    let stored: string | null = null;
    try {
      stored = sessionStorage.getItem("ahr:conversation");
    } catch {
      stored = null;
    }
    if (!stored) return;

    const controller = beginRequest();
    const id = stored;
    readTurns(id, controller.signal)
      .then((restored) => {
        if (controller.signal.aborted) return;
        if (!restored.length) {
          setThreadFailure({ id, message: "上次对话暂无记录。" });
          return;
        }
        setTurns(restored);
        setConversationId(id);
      })
      .catch((error) => {
        if (!controller.signal.aborted) setThreadFailure({ id, message: historyMessage(error) });
      });
    return () => controller.abort();
  }, [beginRequest, initial]);

  useEffect(() => {
    loadThreads();
    return () => listRequest.current?.abort();
  }, [loadThreads]);

  const roundCount = turns.length + Number(loading);
  const roundIndex = selectedTurn ?? roundCount - 1;
  const activeTurn = turns[roundIndex];
  const showPending = pending && roundIndex === turns.length;

  useEffect(() => {
    reading.current?.scrollTo({ top: 0 });
  }, [conversationId, roundIndex]);

  function selectRound(index: number) {
    setSelectedTurn(index === roundCount - 1 ? null : index);
  }

  function clearProgress() {
    setPending(null);
    setStreamed("");
    setStages([]);
  }

  function retainRequest(request: AskRequest, notice: AskError) {
    setError(notice);
    setDraft((prior) => (prior.question ? prior : request));
    inputRef.current?.focus({ preventScroll: true });
  }

  function stop() {
    if (!pending) return;
    conversationRequest.current?.abort();
    conversationRequest.current = null;
    clearProgress();
    retainRequest(pending, { message: "已停止回答", retry: pending, stopped: true });
  }

  function startFresh() {
    setFilter("");
    setThreadFailure(null);
    conversationRequest.current?.abort();
    conversationRequest.current = null;
    setConversationId(null);
    try {
      sessionStorage.removeItem("ahr:conversation");
    } catch {
      // Nothing to clean up if it was never stored.
    }
    setTurns([]);
    setSelectedTurn(null);
    clearProgress();
    setSuggestions([]);
    setError(null);
    setAnswerWindowDraft(null);
    setRangeEditor(null);
    setDraft({ question: "" });
    inputRef.current?.focus();
  }

  /** Reopen a stored thread and keep asking inside it. */
  async function resume(id: string) {
    if (loading) return;
    const { signal } = beginRequest();
    try {
      const restored = await readTurns(id, signal);
      if (signal.aborted) return;
      if (!restored.length) {
        setThreadFailure({ id, message: "这段对话暂无记录。" });
        return;
      }
      setTurns(restored);
      setConversationId(id);
      setSelectedTurn(null);
      setSuggestions([]);
      setAnswerWindowDraft(null);
      setRangeEditor(null);
      setDraft((prior) => ({ question: prior.question }));
      setError(null);
      setHistoryOpen(false);
      try {
        sessionStorage.setItem("ahr:conversation", id);
      } catch {
        // Private mode or a full quota; the thread still works for this page.
      }
      reading.current?.scrollTo({ top: 0 });
      inputRef.current?.focus({ preventScroll: true });
    } catch (error) {
      if (!signal.aborted) setThreadFailure({ id, message: historyMessage(error) });
    }
  }

  async function ask(
    text: string,
    window?: AskWindow,
    previous?: AskRequest["attempt"],
  ) {
    const trimmed = text.trim();
    if (trimmed.length < 2 || loading) return;

    const request = nextAskAttempt(text, window, previous);
    const { attempt } = request;
    const { signal } = beginRequest();
    setError(null);
    setPending({ ...request, startedAt: performance.now() });
    setSelectedTurn(null);
    setDraft((prior) => (prior.question === text ? { ...prior, question: "" } : prior));
    setRangeEditor(null);
    setSuggestions([]);
    setStages([]);
    setStreamed("");

    const fail = (message: string, canRetry = true, retryRequest = request) => {
      retainRequest(retryRequest, { message, retry: canRetry ? retryRequest : undefined });
    };

    // Show the first draft immediately. Coalesce later token bursts into at
    // most one Markdown render per frame. The verified answer never waits.
    let draftFrame: number | undefined;
    let draftText = "";
    const paintDraft = () => {
      draftFrame = undefined;
      if (!signal.aborted) setStreamed(draftText);
    };
    let reader: ReadableStreamDefaultReader<Uint8Array> | undefined;
    try {
      const response = await fetch("/api/ask?stream=1", {
        method: "POST",
        headers: {
          "content-type": "application/json",
          "x-ahr-question-id": attempt.group,
          "x-ahr-attempt": String(attempt.index),
        },
        body: JSON.stringify({
          question: trimmed,
          ...(conversationId ? { conversationId } : {}),
          ...(window ? { timeFrom: window.from, timeTo: window.to } : {}),
        }),
        signal,
      });
      if (signal.aborted) {
        void response.body?.cancel().catch(() => undefined);
        return;
      }

      if (!response.ok || !response.body) {
        const body = await response.json().catch(() => ({}));
        if (!signal.aborted) fail(String(body.error ?? "回答失败"), response.status !== 429);
        return;
      }

      reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let seen: StageEvent[] = [];

      for (;;) {
        const { done, value } = await reader.read();
        if (signal.aborted) return;
        if (done) {
          fail("回答中断");
          return;
        }
        buffer += decoder.decode(value, { stream: true });

        // SSE frames are separated by a blank line. A frame can arrive split
        // across reads, so only whole ones are consumed and the remainder is
        // carried forward.
        const frames = buffer.split("\n\n");
        buffer = frames.pop() ?? "";

        for (const frame of frames) {
          const event = /^event: (.+)$/m.exec(frame)?.[1];
          const data = /^data: (.+)$/m.exec(frame)?.[1];
          if (!event || !data) continue;

          const payload = JSON.parse(data);
          if (event === "stage") {
            seen = [...seen, payload as StageEvent];
            setStages(seen);
          } else if (event === "delta") {
            const first = !draftText;
            draftText += String(payload.text ?? "");
            if (first) paintDraft();
            else draftFrame ??= requestAnimationFrame(paintDraft);
          } else if (event === "answer") {
            // The progress rides along on the turn, so this answer keeps its
            // own trace once the next question has been asked.
            const landed = { ...(payload as AnswerPayload), stages: seen };
            if (landed.metrics?.refusal_cause === "generation_unavailable") {
              const calendar = landed.plan?.time_range?.calendar;
              const retryWindow = request.window ?? (
                landed.plan?.freshness_required && calendar?.wholeDays
                  ? { from: calendar.from, to: calendar.to }
                  : undefined
              );
              fail("生成服务暂时不可用，请重试", true, { ...request, window: retryWindow });
              return;
            }
            // The thread the next question continues. The server mints it on
            // the first turn, so the client never invents an id that would then
            // have to be trusted.
            if (landed.conversationId) {
              setConversationId(landed.conversationId);
              // Survives a reload. `sessionStorage`, not `localStorage`: this is
              // one sitting, and a thread resumed a week later would carry
              // context the reader has forgotten into a corpus that has moved.
              try {
                sessionStorage.setItem(
                  "ahr:conversation",
                  landed.conversationId,
                );
              } catch {
                // Private mode or a full quota. The conversation still works for
                // this page; only resuming after a reload is lost.
              }
            }
            if (landed.queryId && landed.kind !== "clarification") {
              fetch(
                `/api/ask?suggestions=${encodeURIComponent(landed.queryId)}`,
                { signal },
              )
                .then((response) => response.json())
                .then((data) => {
                  if (!signal.aborted) setSuggestions(data.suggestions ?? []);
                })
                .catch(() => undefined);
            }
            // Append. Nothing is replaced, which is the whole design: there is
            // no slot for the previous answer to be evicted from.
            setTurns((prior) => [...prior, landed]);
            setAnswerWindowDraft(null);
            return;
          } else if (event === "error") {
            fail(String(payload.error ?? "回答失败"));
            return;
          }
        }
      }
    } catch {
      if (!signal.aborted) fail("网络错误");
    } finally {
      if (draftFrame !== undefined) cancelAnimationFrame(draftFrame);
      if (reader) {
        void reader.cancel().catch(() => undefined);
        reader.releaseLock();
      }
      if (!signal.aborted) {
        clearProgress();
        loadThreads();
      }
    }
  }

  const empty = turns.length === 0 && !pending && !error;
  const retry = error?.retry;
  const latestCalendar = turns.at(-1)?.plan?.time_range?.calendar;
  const dateFrom = answerWindowDraft?.from ?? latestCalendar?.from ?? "";
  const dateTo = answerWindowDraft?.to ?? latestCalendar?.to ?? "";
  const retryDiffers = retry && (retry.question !== draft.question
    || retry.window?.from !== draft.window?.from || retry.window?.to !== draft.window?.to);
  const otherThreads = threads.filter(
    (t) => t.conversationId !== conversationId,
  );

  const needle = filter.trim().toLowerCase();
  const filteredThreads = otherThreads.filter(row => row.title.toLowerCase().includes(needle));

  return (
    <div className="ask-workspace" data-empty={empty}>
      <aside className="ask-rail" aria-label="问答会话">
        <span className="qa-caption">问答空间</span>
        <span className="qa-privacy">问题和回答对所有访客公开，请勿输入隐私信息。</span>
        <button
          type="button"
          className="chat-new"
          onClick={startFresh}
          disabled={turns.length === 0 && !pending && !error && !threadFailure && !draft.question}
        >
          <span aria-hidden="true">+</span> 新建对话
        </button>
        {threadFailure && (
          <p className="history-notice" role="alert">
            {threadFailure.message} <button className="read-retry" type="button" disabled={loading}
              onClick={() => void resume(threadFailure.id)}>重新打开</button>
          </p>
        )}
        {listStatus !== "ready" && (
          <p className="history-notice" role="status">
            {listStatus === "loading" ? "正在读取公开对话…" : listStatus === "timeout" ? "列表读取超时。" : "暂时无法读取列表。"}
            {listStatus !== "loading" && (
              <>
                {threads.length > 0 && "当前显示上次读取的列表。"}
                <button className="read-retry" type="button" onClick={loadThreads}>重试列表</button>
              </>
            )}
          </p>
        )}
        {listStatus === "ready" && !otherThreads.length && <p className="history-notice">暂无其他公开对话</p>}
        {otherThreads.length > 0 && (
          <details
            className="ask-history"
            open={historyOpen}
            onToggle={(event) => setHistoryOpen(event.currentTarget.open)}
          >
            <summary className="ask-history-title">
              历史对话
              <span className="ask-history-count">{otherThreads.length} 段</span>
              <span className="ask-history-note">公开</span>
            </summary>

            <input type="search" className="history-search" aria-label="搜索公开对话" placeholder="搜索公开对话"
              value={filter} onChange={e => setFilter(e.currentTarget.value)} />
            <ul className="ask-history-list">
              {filteredThreads.length === 0 && <li>没有匹配的对话</li>}
              {filteredThreads.map((row) => (
                <li key={row.conversationId} className="ask-history-row">
                  <button
                    type="button"
                    className="ask-history-head"
                    onClick={() => void resume(row.conversationId)}
                    disabled={loading}
                  >
                    <span className="ask-history-q">{row.title}</span>
                    <span className="ask-history-meta">
                      {row.turns} 轮
                      {row.lastAskedAt && ` · 最后提问 ${formatDate(row.lastAskedAt)}`}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          </details>
        )}
      </aside>
      <div className="chat">
        <nav className="ask-rounds" aria-label="当前对话轮次">
          {roundCount > 0 ? (
            <>
              <span className="chat-head-count" aria-live="polite">
                第 {roundIndex + 1} / {roundCount} 轮
              </span>
              <div className="ask-round-controls">
                {roundCount > 2 && (
                  <select aria-label="跳转轮次" value={roundIndex}
                    onChange={(event) => selectRound(Number(event.target.value))}>
                    {Array.from({ length: roundCount }, (_, i) => (
                      <option key={i} value={i}>
                        第 {i + 1} 轮 · {(turns[i]?.question ?? pending?.question ?? "").slice(0, 30)}
                      </option>
                    ))}
                  </select>
                )}
                <button
                  className="chat-secondary"
                  type="button"
                  disabled={roundIndex <= 0}
                  onClick={() => selectRound(roundIndex - 1)}
                >
                  上一轮
                </button>
                <button
                  className="chat-secondary"
                  type="button"
                  disabled={roundIndex >= roundCount - 1}
                  onClick={() => selectRound(roundIndex + 1)}
                >
                  下一轮
                </button>
              </div>
            </>
          ) : (
            <span className="chat-head-count">新对话</span>
          )}
        </nav>
        <div className="chat-log" ref={reading}>
          {empty && (
            <div className="chat-empty">
              <RadarMark />
              <h2 className="chat-empty-title">今天，想了解哪些 <em>AI 动态</em>？</h2>
              <p>从站内原文查找答案，点击引用编号可核对原文段落。</p>
            </div>
          )}

          {activeTurn && (
            <ChatTurn
              key={activeTurn.queryId ?? roundIndex}
              turn={activeTurn}
              index={roundIndex}
              isLatest={roundIndex === turns.length - 1}
              onEditQuestion={roundIndex === turns.length - 1 && !pending ? () => {
                setDraft((prior) => ({ ...prior, question: activeTurn.question ?? "" }));
                inputRef.current?.focus();
              } : undefined}
            >
              {roundIndex === turns.length - 1 && !pending && (
                <details className="ask-window">
                  <summary className="ask-window-toggle">改时间范围</summary>
                  <div className="ask-window-body">
                    <label>
                      从
                      <input
                        type="date"
                        value={dateFrom}
                        onChange={(event) =>
                          setAnswerWindowDraft({
                            from: event.target.value,
                            to: dateTo,
                          })
                        }
                      />
                    </label>
                    <label>
                      到
                      <input
                        type="date"
                        value={dateTo}
                        onChange={(event) =>
                          setAnswerWindowDraft({
                            from: dateFrom,
                            to: event.target.value,
                          })
                        }
                      />
                    </label>
                    <button
                      type="button"
                      className="ask-window-apply"
                      disabled={loading || !answerWindowDraft || !dateFrom || !dateTo || dateFrom > dateTo}
                      onClick={() => void ask(activeTurn.question ?? "", { from: dateFrom, to: dateTo })}
                    >
                      {latestCalendar?.wholeDays === false ? "按整日重问" : "用这个范围重问"}
                    </button>
                  </div>
                </details>
              )}
            </ChatTurn>
          )}

          {showPending && (
            <article className="chat-turn is-pending">
              <header className="chat-ask">
                <h2 className="chat-question">{pending.question}</h2>
                <span className="chat-time">检索时间 {pending.window ? windowLabel(pending.window) :
                  stages.findLast(event => event.stage === "plan")?.time_range ?? "自动"}</span>
              </header>
              <LiveProgress stages={stages} startedAt={pending.startedAt} drafting={Boolean(streamed)} />
              <div className="chat-reply">
                <div className="ask-answer">
                  <div className="reply-head"><h3>{streamed ? "回答草稿" : "等待回答"}</h3></div>
                  {!streamed && <div className="reply-skeleton" aria-hidden="true"><i /><i /><i /></div>}
                  {/* `.ask-draft`, deliberately *not* `.ask-body`: a partial
                      answer and a verified one must not look the same to
                      anything reading the DOM. Reusing the class made "the
                      answer has landed" indistinguishable from "the first
                      sentence has landed", and three browser tests that had
                      waited on `.ask-body` started asserting against a page
                      whose sources had not been delivered yet. */}
                  {streamed && (
                    <div className="ask-draft" aria-busy="true">
                      {renderAnswerBody(streamed, [], () => {}, null)}
                    </div>
                  )}
                </div>
              </div>
            </article>
          )}
        </div>

        {/* The composer, pinned to the bottom of the box. It stays reachable
            however long the transcript grows, which is what makes this one
            conversation rather than a page you re-submit. */}
        <div className="chat-composer">
          {/* The invitation multi-turn was missing. Clicking asks in the same
              thread, so 「它呢」 keeps working from here — the suggestion and the
              conversation are the same feature seen from two ends. */}
          {suggestions.length > 0 && !loading && (
            <div className="ask-followups">
              <span className="ask-followups-label">接着问：</span>
              {suggestions.map((text) => (
                <button
                  key={text}
                  type="button"
                  className="ask-followup"
                  disabled={rangeEditor !== null}
                  onClick={() => void ask(text, draft.window)}
                >
                  {text}
                </button>
              ))}
            </div>
          )}

          {error && (
            <div className="chat-recovery">
              <div role={error.stopped ? "status" : "alert"}>
                <strong>{error.message}</strong>
                {retryDiffers && (
                  <span className="chat-retry-context">
                    {retry.question} · {windowLabel(retry.window)}
                  </span>
                )}
              </div>
              {retry && (
                <button
                  type="button"
                  className="chat-secondary"
                  onClick={() => void ask(retry.question, retry.window, retry.attempt)}
                >
                  重试
                </button>
              )}
            </div>
          )}

          <div className="chat-tools">
            <button
              className="chat-secondary ask-range-trigger"
              type="button"
              aria-expanded={rangeEditor !== null}
              aria-controls={rangeEditorId}
              disabled={loading}
              onClick={() => {
                if (rangeEditor) {
                  setRangeEditor(null);
                  return;
                }
                const today = dayKey(new Date().toISOString()) ?? "";
                setRangeEditor(draft.window ?? {
                  from: latestCalendar?.from ?? today,
                  to: latestCalendar?.to ?? today,
                });
              }}
            >
              检索时间 <strong>{windowLabel(draft.window)}</strong>
              <span className="ask-range-chevron" aria-hidden="true" />
            </button>
          </div>
          <div id={rangeEditorId}>
            {rangeEditor && (
              <form
                className="ask-range-editor"
                onSubmit={(event) => {
                  event.preventDefault();
                  if (!rangeEditor.from || !rangeEditor.to || rangeEditor.from > rangeEditor.to) return;
                  setDraft((prior) => ({ ...prior, window: rangeEditor }));
                  setRangeEditor(null);
                  inputRef.current?.focus({ preventScroll: true });
                }}
              >
                <div className="ask-range-inputs">
                  <label>
                    开始日期
                    <input
                      type="date"
                      value={rangeEditor.from}
                      onChange={(event) => setRangeEditor({ ...rangeEditor, from: event.target.value })}
                      required
                    />
                  </label>
                  <label>
                    结束日期
                    <input
                      type="date"
                      value={rangeEditor.to}
                      onChange={(event) => setRangeEditor({ ...rangeEditor, to: event.target.value })}
                      required
                    />
                  </label>
                </div>
                <div className="ask-range-actions">
                  <button
                    type="button"
                    className="chat-secondary"
                    onClick={() => {
                      setDraft((prior) => ({ question: prior.question }));
                      setRangeEditor(null);
                      inputRef.current?.focus({ preventScroll: true });
                    }}
                  >
                    恢复自动
                  </button>
                  <button
                    type="submit"
                    className="button ask-range-apply"
                    disabled={!rangeEditor.from || !rangeEditor.to || rangeEditor.from > rangeEditor.to}
                  >
                    应用日期
                  </button>
                </div>
                {rangeEditor.from && rangeEditor.to && rangeEditor.from > rangeEditor.to && (
                  <p className="ask-range-message">结束日期不能早于开始日期。</p>
                )}
              </form>
            )}
          </div>

          <form
            className="ask-form"
            onSubmit={(event) => {
              event.preventDefault();
              if (!rangeEditor) void ask(draft.question, draft.window);
            }}
          >
            <textarea
              rows={empty ? 3 : 1}
              onKeyDown={event => {
                if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
                event.preventDefault();
                if (!loading && !rangeEditor) event.currentTarget.form?.requestSubmit();
              }}
              ref={inputRef}
              className="ask-input"
              value={draft.question}
              onChange={(event) => {
                const question = event.target.value;
                setDraft((prior) => ({ ...prior, question }));
              }}
              placeholder={
                empty ? "输入问题，或选择下方的推荐提问…" : conversationId
                  ? "接着问这个话题…"
                  : "问一个关于 AI 动态的问题…"
              }
              maxLength={300}
              aria-label="问题"
            />
            {loading ? (
              <button
                key="stop"
                className="button ask-stop"
                type="button"
                onClick={(event) => {
                  event.preventDefault();
                  stop();
                }}
              >
                停止
              </button>
            ) : (
              <button key="submit" className="button ask-submit" aria-label="提问" type="submit" disabled={rangeEditor !== null || draft.question.trim().length < 2}>
                提问
              </button>
            )}
          </form>
          {empty && <span className="ask-shortcuts">Enter 发送 · Shift + Enter 换行</span>}
        </div>
        {empty && (
          <div className="ask-examples" role="group" aria-label="示例问题">
            <AskStarters key={windowLabel(draft.window)} range={draft.window} disabled={!!rangeEditor}
              onPick={question => {
                setDraft(prior => ({ ...prior, question }));
                inputRef.current?.focus();
              }} />
          </div>
        )}
      </div>
    </div>
  );
}
