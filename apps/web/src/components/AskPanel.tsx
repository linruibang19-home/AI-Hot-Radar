"use client";

import { useCallback, useEffect, useId, useRef, useState } from "react";

import { AnswerTrace, LiveProgress } from "@/components/AnswerTrace";
import { dayKey, formatDate } from "@/lib/datetime";
import { queryTypeLabel } from "@/lib/query-type-label";

/**
 * The conversation, as one box you keep talking to.
 *
 * This was a search page wearing a chat feature. One answer occupied the page,
 * the next question replaced it, and the transcript existed only in the
 * database — so multi-turn worked end to end and was invisible, which is
 * indistinguishable from not existing. The rebuild inverts what is primary:
 * **`turns` is the page**, an append-only list, and there is no longer a
 * variable holding "the current answer" for the next question to overwrite.
 * The class of bug where submitting a follow-up blanked the screen is gone
 * structurally rather than by being handled.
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

/**
 * Starter questions, each chosen to demonstrate a different property.
 *
 * The page shipped with none, so a first-time visitor faced an empty box with
 * no idea what this corpus can answer — and the refusal example in particular
 * is something nobody would think to try, while being the behaviour that most
 * distinguishes this from a chat box.
 *
 * Tied to the live corpus: the first three are answerable today and the fourth
 * names a model that does not exist. Re-check them when the corpus moves on;
 * an example that has gone stale is worse than no example.
 */
const EXAMPLES: { question: string; shows: string }[] = [
  {
    question: "使用 MXFP4 量化的是哪个模型？",
    shows: "精确型号——纯语义检索会召回成 NVFP4",
  },
  {
    question: "Anthropic 的模型测试引发了几起真实事故？",
    shows: "4 家独立信源佐证同一事件",
  },
  {
    question: "最近一周 llama.cpp 修复了哪些问题？",
    shows: "「最近一周」被解析成绝对时间区间",
  },
  {
    question: "Qwen4-Ultra 的参数量是多少？",
    shows: "语料里没有 → 拒答而不是编造",
  },
];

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
  /** `generate` reports when it begins, because it is the one stage whose end
      coincides with the answer. Every other stage reports on completion. */
  started?: boolean;
}

type AskWindow = { from: string; to: string };
type AskRequest = { question: string; window?: AskWindow };
type AskError = {
  message: string;
  retry?: AskRequest;
  stopped?: boolean;
};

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

    // Hover shows the cited passage; clicking still scrolls to the full entry.
    //
    // The first version of this showed `claim` — the sentence *the model*
    // wrote — in the position where a source quote belongs. On a panel whose
    // entire purpose is proving a fact is grounded, that asks the reader to
    // check the model against itself. `excerpt` is `content_chunk.body_text`,
    // verbatim, and it leads; the claim follows, labelled as the assertion it
    // is, so the two can never again be mistaken for each other.
    return (
      <span key={index} className="cite-wrap">
        <button
          type="button"
          id={turnKey && first ? `mark-${turnKey}-${number}` : undefined}
          className={`cite-ref${active === number ? " is-active" : ""}`}
          onClick={(event) => onFocus(number, event.currentTarget)}
          aria-label={`查看来源 ${number}：${citation.title}`}
        >
          {number}
        </button>
        <span className="cite-pop" role="tooltip">
          <span className="cite-pop-title">{citation.title}</span>
          <span className="cite-pop-meta">
            {citation.sourceName}
            {evidenceDate(citation)}
          </span>
          {citation.excerpt && (
            <span className="cite-pop-excerpt">{citation.excerpt}</span>
          )}
          {citation.claim && (
            <span className="cite-pop-claim">
              <em>本文据此写道：</em>
              {citation.claim}
            </span>
          )}
          {/* The tooltip cannot hold a link — it vanishes as the pointer
              leaves the number — so it says where the link is. */}
          <span className="cite-pop-hint">点击编号查看来源与原文链接</span>
        </span>
      </span>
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
function renderAnswerBody(
  markdown: string,
  citations: Citation[],
  onFocus: (n: number, marker: HTMLButtonElement) => void,
  active: number | null,
  turnKey?: string,
) {
  const blocks: React.ReactNode[] = [];
  let bullets: string[] = [];
  // Shared across every block, so "first occurrence" means first in the whole
  // answer rather than first in each paragraph.
  const seen = new Set<number>();

  const flush = () => {
    if (!bullets.length) return;
    const items = bullets;
    bullets = [];
    blocks.push(
      <ul key={`ul-${blocks.length}`} className="ask-points">
        {items.map((item, index) => (
          <li key={index}>
            {renderWithCitations(
              item,
              citations,
              onFocus,
              active,
              turnKey,
              seen,
            )}
          </li>
        ))}
      </ul>,
    );
  };

  for (const raw of markdown.split("\n")) {
    const line = raw.trim();
    if (!line) {
      flush();
      continue;
    }

    const bullet = /^[-*·]\s+(.*)$/.exec(line);
    if (bullet) {
      bullets.push(bullet[1]);
      continue;
    }

    flush();
    // The first prose block is the conclusion the prompt asks for. Marking it
    // is the whole point: a reader who stops after one paragraph should have
    // the answer.
    const isLead = blocks.length === 0;
    blocks.push(
      <p key={`p-${blocks.length}`} className={isLead ? "ask-lead" : undefined}>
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
 * Its own component with its own citation-focus state, because there are now
 * several on screen at once. A single shared `activeCite` would highlight
 * source 3 in every answer that has one; the ids are scoped by turn for the
 * same reason.
 */
function ChatTurn({
  turn,
  index,
  isLatest,
  children,
}: {
  turn: AnswerPayload;
  index: number;
  isLatest: boolean;
  /** The editable time window, on the newest turn only — re-asking is about
      what to do next, not about editing something already answered. */
  children?: React.ReactNode;
}) {
  const [activeCite, setActiveCite] = useState<number | null>(null);
  const [previewCite, setPreviewCite] = useState<Citation | null>(null);
  const previewRef = useRef<HTMLDialogElement>(null);
  const previewTrigger = useRef<HTMLButtonElement>(null);
  const previewTitle = useId();
  const key = turn.queryId ?? `t${index}`;

  useEffect(() => {
    const dialog = previewRef.current;
    if (previewCite && dialog && !dialog.open) dialog.showModal();
  }, [previewCite]);

  const focusCitation = (number: number, marker: HTMLButtonElement) => {
    if (window.matchMedia("(max-width: 720px), (hover: none)").matches) {
      const citation = turn.citations.find((row) => row.number === number);
      if (citation) {
        previewTrigger.current = marker;
        setPreviewCite(citation);
      }
      return;
    }
    setActiveCite(number);
    // The source list is folded by default, and scrolling to an entry inside a
    // closed <details> does nothing — so clicking [n] looked dead, and the
    // publisher link behind it was unreachable from the answer (2026-09-24).
    // Open it first; the list stays uncontrolled so the reader can fold it back.
    const sources = document.getElementById(`sources-${key}`);
    if (sources instanceof HTMLDetailsElement) sources.open = true;
    document
      .getElementById(`cite-${key}-${number}`)
      ?.scrollIntoView({ behavior: "smooth", block: "center" });
  };

  return (
    <article className={`chat-turn${isLatest ? " is-latest" : ""}`}>
      <div className="chat-ask">
        <span className="chat-avatar" aria-hidden="true">
          你
        </span>
        <div className="chat-bubble">
          {turn.question}
          {turn.askedAt && (
            <time className="chat-time">{formatDate(turn.askedAt)}</time>
          )}
        </div>
      </div>

      <div className="chat-reply">
        <span className="chat-avatar is-ai" aria-hidden="true">
          AI
        </span>
        <div className="ask-answer">
          {/* Two chips, not seven.
              The row grew one chip per feature until it held the evidence
              count, the source count, the alias expansion and the retrieval
              cutoff — four numbers that also appeared further down the same
              answer, twice more each. What has to be *here*, above the answer,
              is only what silently changes what the answer can say: how the
              question was read, and over what window. Everything else moved
              into the funnel disclosure at the bottom, stated once. */}
          {turn.kind !== "clarification" && turn.plan && (turn.plan.query_type || turn.plan.time_range) && (
            <div className="ask-plan">
              {turn.plan.query_type && (
                <span className="ask-plan-chip">
                  {queryTypeLabel(turn.plan.query_type)}
                </span>
              )}
              {turn.plan.time_range ? (
                <span className="ask-plan-chip ask-plan-range">
                  {turn.plan.freshness_required === false && "时间参考 "}
                  {turn.plan.time_range.calendar?.text ?? "时间范围未知"}
                </span>
              ) : (
                <span className="ask-plan-chip">全部时间</span>
              )}
              {children}
            </div>
          )}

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
          ) : turn.refused ? (
            <div className="ask-refusal">
              <strong>没有足够证据回答这个问题。</strong>
              <p>
                {turn.refusalReason ??
                  "检索到的内容不足以支持一个可核实的回答。"}
              </p>
              <p className="ask-refusal-note">
                这是刻意的：本站不会用模型的常识补答，没有来源支撑的内容不会显示。
              </p>

              {/* A refusal used to end here. The system knows exactly what it
                  read; showing it turns a dead end into something the reader
                  can act on — usually by noticing the window is wrong. */}
              {turn.considered?.length > 0 && (
                <div className="ask-considered">
                  <p className="ask-considered-title">
                    检索到但不足以支撑回答的内容：
                  </p>
                  <ul>
                    {turn.considered.slice(0, 5).map((row) => (
                      <li key={row.itemId}>
                        <a href={`/items/${row.itemId}`}>{row.title}</a>
                        <span className="ask-source-meta">
                          {row.sourceName}
                          {evidenceDate(row)}
                        </span>
                      </li>
                    ))}
                  </ul>
                </div>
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

          {turn.limitations.length > 0 && (
            <ul className="ask-limitations">
              {turn.limitations.map((limitation) => (
                <li key={limitation}>{limitation}</li>
              ))}
            </ul>
          )}

          {previewCite && (
            <dialog
              ref={previewRef}
              className="ask-citation-preview"
              aria-labelledby={previewTitle}
              onClose={() => {
                setPreviewCite(null);
                previewTrigger.current?.focus({ preventScroll: true });
              }}
            >
              <div className="ask-citation-preview-head">
                <h3 id={previewTitle}>{previewCite.title}</h3>
                <button type="button" onClick={() => previewRef.current?.close()}>
                  关闭
                </button>
              </div>
              <p className="ask-source-meta">
                {previewCite.sourceName}{evidenceDate(previewCite)}
              </p>
              {previewCite.excerpt && (
                <blockquote className="ask-source-excerpt">{previewCite.excerpt}</blockquote>
              )}
              <a className="ask-citation-original" href={previewCite.url} target="_blank" rel="noopener noreferrer">
                阅读原文 ↗
              </a>
            </dialog>
          )}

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
                  const tier = TIERS[citation.sourceTier];
                  return (
                    <li
                      key={citation.number}
                      id={`cite-${key}-${citation.number}`}
                      className={`ask-source${activeCite === citation.number ? " is-active" : ""}`}
                    >
                      {/* The return leg. Clicking [n] in the answer brings you
                          here; nothing brought you back, so a reader who had
                          scrolled through eight sources had to hunt for the
                          sentence that cited the one they were reading. */}
                      <button
                        type="button"
                        className="ask-source-no"
                        onClick={() => {
                          setActiveCite(citation.number);
                          document
                            .getElementById(`mark-${key}-${citation.number}`)
                            ?.scrollIntoView({
                              behavior: "smooth",
                              block: "center",
                            });
                        }}
                        title="回到答案里用到它的那句话"
                      >
                        [{citation.number}]
                      </button>
                      <div>
                        <div className="ask-source-head">
                          {/* Internal first: the detail page carries the Chinese
                              summary, entities and the event timeline. The
                              publisher's own copy is one click further, never
                              replaced. */}
                          <a href={`/items/${citation.itemId}`}>
                            {citation.title}
                          </a>
                          {tier && (
                            <span className={`tier-badge ${tier.className}`}>
                              {tier.label}
                            </span>
                          )}
                          {/* M3's whole purpose, finally visible where it
                              changes a reader's mind: this is not one outlet's
                              word. */}
                          {citation.independentSources > 1 && (
                            <a
                              className="corroboration-badge"
                              href={
                                citation.storySlug
                                  ? `/stories/${citation.storySlug}`
                                  : "/stories"
                              }
                            >
                              {citation.independentSources} 家独立信源
                            </a>
                          )}
                          {supportBadge(citation.supportScore)}
                        </div>
                        <div className="ask-source-meta">
                          {citation.sourceName}
                          {evidenceDate(citation)}
                          {" · "}
                          <a
                            href={citation.url}
                            target="_blank"
                            rel="noopener noreferrer"
                          >
                            阅读原文 ↗
                          </a>
                        </div>
                        {/* Source first, claim second. The list had only the
                            claim, labelled 「支撑：」 — which named the source's
                            role while printing the model's words. */}
                        {citation.excerpt && (
                          <blockquote className="ask-source-excerpt">
                            {citation.excerpt}
                          </blockquote>
                        )}
                        {citation.claim && (
                          <div className="ask-source-claim">
                            本文据此写道：{citation.claim}
                          </div>
                        )}
                      </div>
                    </li>
                  );
                })}
              </ol>
            </details>
          )}

          {/* The pipeline, as one line that opens. Everything the old footer,
              the old progress panel and the old trace panel each said a piece
              of is stated once here — including the timings, which now come
              from the answer's own `stages_ms` rather than from progress
              events a permalink never receives. */}
          {/* The permalink lives on the funnel's own summary line now — see
              `AnswerTrace`. Kept out here it had to sit either beside a
              shrunken disclosure or below the whole open panel, and the second
              put it a screen and a half from the control that moved it. */}
          {turn.kind !== "clarification" && (
            <div className="ask-foot">
              <AnswerTrace turn={turn} />
            </div>
          )}
        </div>
      </div>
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
  // The transcript, and the only thing that decides what is on screen. There is
  // deliberately no "current answer" variable: that one was what the next
  // question overwrote, and clearing it to show progress is what emptied the
  // page mid-conversation.
  const [turns, setTurns] = useState<AnswerPayload[]>(initial ? [initial] : []);
  // The question being answered right now, appended after the transcript rather
  // than replacing any of it.
  const [pending, setPending] = useState<AskRequest | null>(null);
  const loading = pending !== null;
  const [error, setError] = useState<AskError | null>(null);
  const [stages, setStages] = useState<StageEvent[]>([]);
  // Text already checked by the server, shown while waiting for the final
  // answer and its citations. A disconnected turn leaves no partial answer.
  const [streamed, setStreamed] = useState("");
  const [threads, setThreads] = useState<ThreadSummary[]>([]);
  const [answerWindowDraft, setAnswerWindowDraft] = useState<AskWindow | null>(null);
  const [rangeEditor, setRangeEditor] = useState<AskWindow | null>(null);
  const rangeEditorId = useId();
  const [conversationId, setConversationId] = useState<string | null>(
    initial?.conversationId ?? null,
  );
  // Follow-ups this answer's own sources could support. Fetched after it
  // renders, so the answer is never slower for them.
  const [suggestions, setSuggestions] = useState<string[]>([]);

  // The conversation list, open only while the reader is choosing from it. It
  // is a drawer, not a panel: leaving it open under the box would put a stack
  // of other conversations between the answer and the next question.
  const [historyOpen, setHistoryOpen] = useState(false);

  const bottom = useRef<HTMLDivElement | null>(null);
  const box = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const conversationRequest = useRef<AbortController | null>(null);

  const beginRequest = useCallback(() => {
    conversationRequest.current?.abort();
    const controller = new AbortController();
    conversationRequest.current = controller;
    return controller;
  }, []);

  useEffect(() => () => conversationRequest.current?.abort(), []);

  const loadThreads = useCallback(() => {
    fetch("/api/ask?threads=1")
      .then((r) => r.json())
      .then((body) => setThreads((body.threads ?? []) as ThreadSummary[]))
      .catch(() => {
        /* the conversation list is an enhancement; asking works without it */
      });
  }, []);

  // Restore the thread this browser was in the middle of. Without it a reload
  // dropped the conversation and left the reader looking at the site's shared
  // history instead of their own — the two were being served by one route.
  useEffect(() => {
    let stored: string | null = null;
    try {
      stored = sessionStorage.getItem("ahr:conversation");
    } catch {
      stored = null;
    }
    if (!stored || initial) return;

    const controller = beginRequest();
    fetch(`/api/ask?conversation=${encodeURIComponent(stored)}`, {
      signal: controller.signal,
    })
      .then((response) => response.json())
      .then((data) => {
        const restored: AnswerPayload[] = data.turns ?? [];
        if (controller.signal.aborted || restored.length === 0) return;
        setTurns(restored);
        setConversationId(stored);
      })
      .catch(() => undefined);
    return () => controller.abort();
  }, [beginRequest, initial]);

  useEffect(loadThreads, [loadThreads]);

  // Follow the conversation down as it grows. Only on submit: scrolling when
  // the answer lands would move the page under a reader already reading the
  // streamed copy of the same text.
  useEffect(() => {
    if (pending)
      bottom.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [pending]);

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
    conversationRequest.current?.abort();
    conversationRequest.current = null;
    setConversationId(null);
    try {
      sessionStorage.removeItem("ahr:conversation");
    } catch {
      // Nothing to clean up if it was never stored.
    }
    setTurns([]);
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
      const response = await fetch(
        `/api/ask?conversation=${encodeURIComponent(id)}`,
        { signal },
      );
      const data = await response.json();
      const restored: AnswerPayload[] = data.turns ?? [];
      if (signal.aborted || restored.length === 0) return;
      setTurns(restored);
      setConversationId(id);
      setSuggestions([]);
      setAnswerWindowDraft(null);
      setRangeEditor(null);
      setDraft((prior) => ({ question: prior.question }));
      setError(null);
      // The list has done its job. Leaving it open would keep a stack of other
      // conversations under the one just opened, which is the shape the reader
      // was looking at when they said the page was a pile of records.
      setHistoryOpen(false);
      try {
        sessionStorage.setItem("ahr:conversation", id);
      } catch {
        // Private mode or a full quota; the thread still works for this page.
      }
      // To the top of the conversation, not the bottom: a thread being reopened
      // is one to read from the beginning.
      box.current?.scrollIntoView({ behavior: "smooth", block: "start" });
      inputRef.current?.focus();
    } catch {
      if (!signal.aborted) setError({ message: "这段对话没能打开，请重试" });
    }
  }

  async function ask(
    text: string,
    window?: AskWindow,
  ) {
    const trimmed = text.trim();
    if (trimmed.length < 2 || loading) return;

    const request = { question: text, window };
    const { signal } = beginRequest();
    setError(null);
    setPending(request);
    setDraft((prior) => (prior.question === text ? { ...prior, question: "" } : prior));
    setRangeEditor(null);
    setSuggestions([]);
    setStages([]);
    setStreamed("");

    const fail = (message: string, canRetry = true) => {
      retainRequest(request, { message, retry: canRetry ? request : undefined });
    };

    let reader: ReadableStreamDefaultReader<Uint8Array> | undefined;
    try {
      const response = await fetch("/api/ask?stream=1", {
        method: "POST",
        headers: { "content-type": "application/json" },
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
            setStreamed((prior) => prior + String(payload.text ?? ""));
          } else if (event === "answer") {
            // The progress rides along on the turn, so this answer keeps its
            // own trace once the next question has been asked.
            const landed = { ...(payload as AnswerPayload), stages: seen };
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
  // Threads other than the open one. The open one is rendered in full above;
  // listing it again would offer the reader a link to where they already are.
  const otherThreads = threads.filter(
    (t) => t.conversationId !== conversationId,
  );

  return (
    <>
      <div className="chat" ref={box}>
        {/* Which conversation this is, and the way out of it. 换个新话题 used to
            live in the note under the composer — a line of explanatory text is
            not where a control goes, and the reader looking for "new chat"
            found nothing. */}
        <div className="chat-head">
          <div className="chat-head-what">
            {conversationId && turns.length > 0 ? (
              <>
                <span className="ask-session-dot" aria-hidden="true" />
                <span className="chat-head-topic" title={turns[0].question}>
                  {turns[0].question}
                </span>
                <span className="chat-head-count">{turns.length} 轮</span>
              </>
            ) : (
              <span className="chat-head-fresh">新对话</span>
            )}
          </div>
          <button
            type="button"
            className="chat-new"
            onClick={startFresh}
            // Disabled on an empty box rather than hidden: a control that
            // disappears when it has nothing to do is one the reader cannot
            // find when it does.
            disabled={turns.length === 0 && !pending && !error}
          >
            ＋ 新建对话
          </button>
        </div>

        <div className="chat-log">
          {empty && (
            <div className="chat-empty">
              <h2 className="chat-empty-title">示例问题</h2>
              <div className="ask-examples" role="group" aria-label="示例问题">
                {EXAMPLES.map((example) => (
                  <button
                    key={example.question}
                    type="button"
                    className="ask-example"
                    title={example.shows}
                    disabled={rangeEditor !== null}
                    onClick={() => void ask(example.question, draft.window)}
                  >
                    {example.question}
                  </button>
                ))}
              </div>
            </div>
          )}

          {turns.map((turn, index) => (
            <ChatTurn
              key={turn.queryId ?? index}
              turn={turn}
              index={index}
              isLatest={index === turns.length - 1}
            >
              {/* Displaying the resolved window was half the promise. A reader
                  who sees the wrong week should be able to fix it rather than
                  conclude the system is broken; until now fixing it meant
                  retyping the question and hoping. Newest turn only: re-asking
                  is about what to do next. */}
              {index === turns.length - 1 && !pending && (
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
                      onClick={() => void ask(turn.question ?? "", { from: dateFrom, to: dateTo })}
                    >
                      {latestCalendar?.wholeDays === false ? "按整日重问" : "用这个范围重问"}
                    </button>
                  </div>
                </details>
              )}
            </ChatTurn>
          ))}

          {/* The turn in flight. An extra entry at the end of the transcript,
              never a replacement for it — the previous answer stays exactly
              where the reader left it while this one is written. */}
          {pending && (
            <article className="chat-turn is-pending">
              <div className="chat-ask">
                <span className="chat-avatar" aria-hidden="true">
                  你
                </span>
                <div className="chat-bubble">
                  {pending.question}
                  {pending.window && (
                    <span className="chat-time">检索时间 {windowLabel(pending.window)}</span>
                  )}
                </div>
              </div>
              <div className="chat-reply">
                <span className="chat-avatar is-ai" aria-hidden="true">
                  AI
                </span>
                <div className="ask-answer" aria-busy="true">
                  {stages.length > 0 && <LiveProgress stages={stages} />}
                  {/* `.ask-draft`, deliberately *not* `.ask-body`: a partial
                      answer and a verified one must not look the same to
                      anything reading the DOM. Reusing the class made "the
                      answer has landed" indistinguishable from "the first
                      sentence has landed", and three browser tests that had
                      waited on `.ask-body` started asserting against a page
                      whose sources had not been delivered yet. */}
                  {streamed && (
                    <div className="ask-draft">
                      {renderAnswerBody(streamed, [], () => {}, null)}
                    </div>
                  )}
                  <p className="ask-meta ask-streaming" aria-live="polite">
                    {streamed ? "正在生成…" : "正在检索证据…"}
                  </p>
                </div>
              </div>
            </article>
          )}

          <div ref={bottom} />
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
                <button type="button" className="chat-secondary" onClick={() => void ask(retry.question, retry.window)}>
                  重试
                </button>
              )}
            </div>
          )}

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
            <input
              ref={inputRef}
              className="ask-input"
              value={draft.question}
              onChange={(event) => {
                const question = event.target.value;
                setDraft((prior) => ({ ...prior, question }));
              }}
              placeholder={
                conversationId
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
              <button key="submit" className="button ask-submit" type="submit" disabled={rangeEditor !== null}>
                提问
              </button>
            )}
          </form>
        </div>
      </div>

      {/* Earlier conversations, one row per thread. Clicking reopens the whole
          thread in the box above and keeps asking inside it — the resumable
          unit is the conversation, not one line of it. */}
      {otherThreads.length > 0 && (
        <details
          className="ask-history"
          open={historyOpen}
          onToggle={(event) => setHistoryOpen(event.currentTarget.open)}
        >
          <summary className="ask-history-title">
            历史对话
            <span className="ask-history-count">{otherThreads.length} 段</span>
            {/* 原文写的是「暂无账号体系……（M5 加鉴权后按人区分）」。里程碑编号
                是内部路线图，对读者没有意义；他们只需要知道这些不是私人记录。 */}
            <span className="ask-history-note">公开</span>
          </summary>

          <ul className="ask-history-list">
            {otherThreads.map((row) => (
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
                    {row.lastAskedAt && ` · ${formatDate(row.lastAskedAt)}`}
                    <span className="ask-history-resume">继续这段对话 →</span>
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </details>
      )}
    </>
  );
}
