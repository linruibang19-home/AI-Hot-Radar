import { useEffect, useState } from "react";

import type { AnswerPayload, TraceRow } from "@/components/AskPanel";
import { formatDateTime } from "@/lib/datetime";
import { queryTypeLabel } from "@/lib/query-type-label";

/**
 * One answer's whole pipeline, as one line you can open.
 *
 * This replaces two panels that split the same chain in half. 「检索过程」 drew
 * four ticks from the SSE progress events and 「为什么是这几条证据」 drew a
 * forty-row table from `rag_trace`, so a reader following the funnel had to
 * open two disclosures and reconcile them by eye — and they did not reconcile:
 * one said 「101 条候选」 and the other 「40 个候选」, which are both true and
 * name different stages. They are one funnel here, with every step named:
 *
 *     稠密 60 ┐
 *     关键词 40 ├→ 融合 99 → 重排 40 → 证据 10 → 引用 8
 *     实体+时间 N ┘
 *
 * The channels are stacked rather than summed into a single 「召回」. Merging
 * them hid the argument for hybrid retrieval on the line most people read, and
 * made recall look like one search feeding the reranker directly — which is
 * what the first person shown this panel asked about.
 *
 * The summary line is *not* inside the disclosure. Collapsing the whole chain
 * behind a click is the black box this feature exists to remove; forty rows
 * open by default on every turn is a different kind of unreadable. The line
 * states the funnel, the disclosure holds the evidence for it.
 *
 * Everything above comes from `metrics` and `trace`, both of which are stored
 * with the answer. The SSE stage events are used only while a question is in
 * flight — reading them afterwards is what made the permalink show a panel with
 * no timings, since a stored answer never replays its progress stream.
 */

const OUTCOMES: Record<
  string,
  { label: string; className: string; hint: string }
> = {
  cited: {
    label: "被引用",
    className: "trace-cited",
    hint: "进入证据集，并且答案里确实引用了它",
  },
  evidence_uncited: {
    label: "未引用",
    className: "trace-evidence",
    hint: "模型读到了它，但没有在答案里引用——通常是它没有回答这个问题",
  },
  dropped_document_cap: {
    label: "同篇超额",
    className: "trace-dropped",
    hint: "同一篇文档已经占了 2 段。一篇文档无论多长，仍然只是一个来源",
  },
  dropped_entity_scope: {
    label: "非目标实体",
    className: "trace-dropped",
    hint: "候选没有被标注为所选实体的主题资料",
  },
  dropped_source_cap: {
    label: "同信源超额",
    className: "trace-dropped",
    hint: "同一家信源已占满 3 段。一家媒体发多少篇，都只是一家的说法",
  },
  dropped_story_fold: {
    label: "同事件折叠",
    className: "trace-dropped",
    hint: "同一事件已有其他信源入选。独立性按信源计，不按文章计",
  },
  dropped_budget: {
    label: "预算已满",
    className: "trace-dropped",
    hint: "证据位被前面的候选占满了，它本身没有被判为冗余",
  },
  ranked_out: {
    label: "未进证据",
    className: "trace-out",
    hint: "排序没能把它送进证据集",
  },
};

/* §6 的五条调整，展开成读者能核对的说法。Keys are the labels `fusion.py`
   writes, not a parallel vocabulary — a mismatch renders the raw key and
   silently stops explaining anything, which is how `primary` shipped against
   an emitter that writes `primary_source`. */
const BOOSTS: Record<string, string> = {
  primary_source: "一手信源 +0.08",
  in_time_window: "落在时间窗内 +0.05",
  entity_subject: "问题实体是主语 +0.05",
  repost: "疑似转载 −0.10",
  opinion_for_fact: "观点用于事实题 −0.15",
};

/**
 * Stage names, for the breakdown that is derived rather than declared.
 *
 * A fixed list of four was tried first and 「其他」 came out the largest bar on
 * the first real answer — 5488ms of 15.0s, more than generation. A breakdown
 * whose biggest row is 「everything I did not name」 explains nothing. The bar
 * is built from `stages_ms` itself now, so a stage added to the pipeline shows
 * up here without anyone remembering to add it.
 */
const STAGE_LABELS: Record<string, string> = {
  plan: "理解问题",
  embed: "向量化",
  dense: "稠密召回",
  sparse: "关键词召回",
  fuse: "融合排序",
  rerank: "重排",
  select: "证据筛选",
  parent: "扩展母块",
  generate: "生成",
  support: "支持度校验",
  numeric_audit: "数字核验",
};

/** Stages below this share of the total are summed rather than listed; six
    rows is the point past which a legend stops being read. */
const TIMING_FLOOR = 0.02;
const TIMING_ROWS = 6;

/**
 * The retrieval channels, by the names `service.retrieve` writes.
 *
 * There are three, not two. `temporal` (or `entity_temporal`, when the question
 * resolves to known vendors) runs whenever the planner produced a time window,
 * and the panel had a hard-coded 「双通道召回 稠密 N · 关键词 N」 that read two
 * keys out of `metrics.channels` and silently dropped whatever else was in
 * there — while the candidate table beside it displayed `sparse+entity_temporal`
 * on nearly every row. Rendering the map rather than two of its keys is what
 * makes a fourth channel visible on the day it is added.
 */
const CHANNELS: Record<string, string> = {
  dense: "稠密",
  sparse: "关键词",
  temporal: "时间窗",
  entity_temporal: "实体+时间",
};

function rank(value: number | null) {
  return value === null ? <span className="trace-none">—</span> : <>#{value}</>;
}

function score(value: number | null) {
  return value === null ? "" : value.toFixed(4);
}

const STEP_NAMES = ["理解问题", "检索原文", "生成答案", "数字核验", "引用核验"];

function duration(ms: number) {
  return ms < 1000 ? ms + " ms" : (ms / 1000).toFixed(1) + " 秒";
}

function auditLabel(status?: string) {
  if (status === "skipped") return "未触发";
  if (typeof status === "string" && status.endsWith("_fail_closed")) return "未通过";
  if (status === "passed" || status === "repaired") return "已完成";
  return undefined;
}

/** Only show recorded work. There may be no audit, e.g. a composite brief. */
export function CompletedProgress({ turn }: { turn: AnswerPayload }) {
  const metrics = turn.metrics;
  if (!metrics || turn.kind === "clarification" || turn.kind === "corpus_stats") return null;
  const cached = metrics.cache?.outcome;
  if (cached === "exact" || cached === "semantic") {
    return <div className="ask-finished">已复用{cached === "exact" ? "相同" : "相似"}问题的回答 · 本轮未重新生成</div>;
  }
  const ms = metrics.stages_ms ?? {};
  const retrieval = ["embed", "dense", "sparse", "temporal", "fuse", "rerank", "select", "parent", "capability_retrieval"]
    .flatMap(name => ms[name] == null ? [] : [ms[name]]);
  const audit = auditLabel(metrics.numeric_audit?.status);
  const timings = [ms.plan, retrieval.length ? retrieval.reduce((a, b) => a+b) : undefined,
    ms.generate, ms.numeric_audit, ms.support];
  if (!timings.some(t => t != null) && !audit) return null;
  return (
    <div className="ask-finished">
      <ol className="ask-steps" aria-label="本轮处理记录">
        {STEP_NAMES.map((name, index) => {
          const value = timings[index];
          const note = index === 3 ? audit : undefined;
          if (value == null && !note) return null;
          return (
            <li key={name} data-past={!turn.refused && (!note || note === "已完成")} data-audit={note}>
              {name}<span>{note && note !== "已完成" ? note : value == null ? note : duration(value)}</span>
            </li>
          );
        })}
      </ol>
      {metrics.total_ms != null && <strong>整轮 {duration(metrics.total_ms)}</strong>}
    </div>
  );
}

/** Local elapsed time never advances a stage. Only server events can do that. */
export function LiveProgress({
  stages, startedAt, drafting,
}: {
  stages: NonNullable<AnswerPayload["stages"]>;
  startedAt: number;
  drafting: boolean;
}) {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const tick = () => setSeconds(Math.floor((performance.now() - startedAt) / 1000));
    const interval = window.setInterval(tick, 1000);
    return () => window.clearInterval(interval);
  }, [startedAt]);

  const last = stages.at(-1);
  const stage = last?.stage;
  const evidence = stages.findLast(event => event.stage === "select")?.evidence;
  const audit = stages.findLast(event => event.stage === "numeric_audit");
  const note = auditLabel(audit?.status);
  const rechecking = audit?.attempt === 2;
  const step = stage === "support" ? 4 : stage === "numeric_audit" ? 3 :
    stage === "generate" ? 2 : stage === "prepare" ? 0 : stage && stage !== "cache" ? 1 : -1;
  const labels: Record<string, string> = {
    prepare: "正在理解问题",
    cache: "正在读取缓存答案",
    fuse: "正在筛选原文",
    rerank: "正在筛选原文",
    select: "正在筛选原文",
    parent: "正在筛选原文",
    capability_search: "正在检索已确认型号的能力证据",
    generate: last?.finished ? "已生成草稿" : "正在整理答案",
    numeric_audit: note ? "数字核验" + note : rechecking ? "正在复核数字关系" : "正在核验数字关系",
    support: last?.ms != null ? "正在整理核验结果" : "正在核对引用",
  };
  const finished = last?.finished || (step === 3 && note) || (step === 4 && last?.ms != null);
  return (
    <div className="ask-wait">
      <div className="ask-wait-line">
        <p className="ask-progress" role="status">
          <span aria-hidden="true" />
          {stage ? labels[stage] ?? "正在查找原文" : "已提交，等待响应"}
        </p>
        <span role="timer">已用 {seconds} 秒</span>
      </div>
      {stage !== "cache" && (
        <ol className="ask-steps" aria-label="回答进度">
          {STEP_NAMES.map((label, i) => {
            const done = i === 3 ? note === "已完成" : i < step || (i === step && !!finished);
            const detail = i === 1 && evidence != null ? evidence + " 段" :
              i === 3 ? note ?? (step > 3 ? "无记录" : null) : null;
            return (
              <li key={label} aria-current={i === step && !finished ? "step" : undefined}
                data-past={done} data-audit={i === 3 ? note : undefined}>
                {label}{detail && <span>{detail}</span>}
              </li>
            );
          })}
        </ol>
      )}
      {step === 3 && !note && <div className="numeric-notice">
        <b>{rechecking ? "数字核验 · 第二次检查" : "数字核验进行中"}</b> 正在对照原文检查数值、单位和比较基准，草稿可能调整。
      </div>}
      {drafting && <small>以下为草稿，引用尚未核验</small>}
      {!drafting && seconds >= 10 && <small>可以停止后按原问题和日期重试。</small>}
    </div>
  );
}

export function AnswerTrace({ turn }: { turn: AnswerPayload }) {
  const rows: TraceRow[] = turn.trace ?? [];
  const metrics = turn.metrics ?? {};
  const cache = metrics.cache;
  const cached = Boolean(cache?.outcome && cache.outcome !== "miss");

  // The funnel, each number from the stage that produced it. `fused` and the
  // rerank window were the two that used to be shown side by side as if they
  // were the same quantity.
  const recalled = metrics.fused ?? null;
  const channels = Object.entries(metrics.channels ?? {})
    .filter(([, count]) => (count ?? 0) > 0)
    .map(([key, count]) => ({
      key,
      label: CHANNELS[key] ?? key,
      count: count as number,
    }));
  const reranked = rows.length || null;
  const evidence = metrics.evidence ?? null;
  const cited = turn.citations.length;

  const rescued = rows.filter(
    (r) =>
      r.fusedRank !== null &&
      r.rerankRank !== null &&
      r.rerankRank < r.fusedRank,
  ).length;
  const sparseOnly = rows.filter(
    (r) => r.denseRank === null && r.sparseRank !== null,
  ).length;

  // Default to the passages that reached the model. The other thirty are the
  // answer to "why not that article", which is a question a reader asks second.
  const inEvidence = rows.filter(
    (r) => r.outcome === "cited" || r.outcome === "evidence_uncited",
  );

  const timings = metrics.stages_ms ?? {};
  const totalMs = metrics.total_ms ?? 0;
  const ranked = Object.entries(timings)
    .map(([key, ms]) => ({ key, label: STAGE_LABELS[key] ?? key, ms }))
    .filter((t) => t.ms > 0)
    .sort((a, b) => b.ms - a.ms);
  const named = ranked
    .slice(0, TIMING_ROWS)
    .filter((t) => !totalMs || t.ms / totalMs >= TIMING_FLOOR);
  // Whatever is left, including the time between stages — connection setup,
  // persistence, the JSON on the wire. Stating it is honest; it is only a
  // problem when it is the largest bar, which is what a hard-coded list of
  // four stages made it.
  const other = Math.max(0, totalMs - named.reduce((sum, t) => sum + t.ms, 0));

  const permalink = turn.queryId ? (
    <a
      className="ask-permalink"
      href={`/ask/${turn.queryId}`}
      // A link inside a `<summary>` still toggles the disclosure on the way up.
      onClick={(event) => event.stopPropagation()}
    >
      永久链接
    </a>
  ) : null;

  const range = turn.plan?.time_range;
  const calendar = range?.calendar;
  if (!rows.length && !totalMs && !calendar) {
    // No retrieval details to show, but the answer is still addressable.
    return permalink;
  }

  return (
    <details className="funnel">
      <summary className="funnel-line">
        <span className="funnel-more">检索详情</span>
        <span className="funnel-aside">
          {cached
            ? cache?.outcome === "semantic"
              ? "命中语义缓存"
              : "命中缓存"
            : totalMs
              ? `${(totalMs / 1000).toFixed(1)}s`
              : null}
        </span>
        {permalink}
      </summary>

      <div className="funnel-body">
        <span className="funnel-steps">
          {channels.length > 0 && (
            <>
              <span className="funnel-fan">
                {channels.map((c) => (
                  <span key={c.key} className="funnel-fan-row">
                    {c.label} <b>{c.count}</b>
                  </span>
                ))}
              </span>
              <i aria-hidden="true">→</i>
            </>
          )}
          {recalled !== null && (
            <>
              <span>
                融合 <b>{recalled}</b>
              </span>
              <i aria-hidden="true">→</i>
            </>
          )}
          {reranked !== null && (
            <>
              <span>
                重排 <b>{reranked}</b>
              </span>
              <i aria-hidden="true">→</i>
            </>
          )}
          {evidence !== null && (
            <>
              <span>
                证据 <b>{evidence}</b>
              </span>
              <i aria-hidden="true">→</i>
            </>
          )}
          <span>
            引用 <b>{cited}</b>
          </span>
        </span>
        {named.length > 0 && (
          <section className="funnel-part">
            <h4>耗时分布</h4>
            <div className="funnel-bar" aria-hidden="true">
              {named.map((t, index) => (
                <span
                  key={t.key}
                  className={`funnel-seg seg-${index + 1}`}
                  style={{ flexGrow: t.ms }}
                  title={`${t.label} ${t.ms}ms`}
                />
              ))}
              {other > 0 && (
                <span
                  className="funnel-seg seg-other"
                  style={{ flexGrow: other }}
                />
              )}
            </div>
            <ul className="funnel-legend">
              {named.map((t, index) => (
                <li key={t.key}>
                  <i className={`seg-${index + 1}`} aria-hidden="true" />
                  {t.label}
                  <b>{t.ms}ms</b>
                </li>
              ))}
              {other > 0 && (
                <li>
                  <i className="seg-other" aria-hidden="true" />
                  其他
                  <b>{other}ms</b>
                </li>
              )}
            </ul>
          </section>
        )}

        <section className="funnel-part">
          <h4>关键决策</h4>
          <dl className="funnel-facts">
            {/* Always shown, including when nothing was rewritten. 「原样检索」
                is a fact worth stating: it says the retriever searched exactly
                what was typed, which is the baseline a reader needs before the
                other rows mean anything. Rendering the row only on follow-ups
                made the absence of rewriting indistinguishable from the panel
                not tracking it. */}
            <dt>检索用的问题</dt>
            <dd>
              {turn.rewrittenQuestion ? (
                <>
                  {turn.rewrittenQuestion}
                  <span className="funnel-hint">
                    追问已补全上下文，原话是「{turn.question}」
                  </span>
                </>
              ) : (
                <span className="funnel-plain">原样检索，未改写</span>
              )}
            </dd>
            {turn.plan?.query_type && (
              <>
                <dt>问题类型</dt>
                <dd>{queryTypeLabel(turn.plan.query_type)}</dd>
              </>
            )}
            <dt>{range && turn.plan?.freshness_required === false ? "时间参考" : "时间窗"}</dt>
            <dd>
              {range ? calendar?.text ?? "时间范围未知" : turn.plan ? "全部时间" : "时间范围未知"}
              {calendar && (
                <span className="funnel-hint">按发布时间，缺失时按收录时间</span>
              )}
            </dd>
            {channels.length > 0 && (
              <>
                {/* Counted, not asserted. The heading said 「双通道」 above a
                    map that routinely held three, because the temporal channel
                    runs whenever the planner resolved a window. */}
                <dt>{channels.length} 路召回</dt>
                <dd>
                  {channels.map((c) => `${c.label} ${c.count}`).join(" · ")} →
                  融合 {recalled ?? 0}
                  {sparseOnly > 0 && (
                    <span className="funnel-hint">
                      其中 {sparseOnly} 条只有关键词通道召回到——纯语义检索会把
                      MXFP4 召回成 NVFP4
                    </span>
                  )}
                </dd>
              </>
            )}
            {metrics.aliases && metrics.aliases.length > 0 && (
              <>
                <dt>别名扩展</dt>
                <dd>{metrics.aliases.join(" · ")}</dd>
              </>
            )}
            {metrics.selection?.distinct_sources != null && (
              <>
                <dt>信源去重</dt>
                <dd>
                  证据集覆盖 {metrics.selection.distinct_sources} 家信源
                  {metrics.selection.source_capped
                    ? `，另有 ${metrics.selection.source_capped} 条因同信源超额被丢弃`
                    : ""}
                </dd>
              </>
            )}
            {rescued > 0 && (
              <>
                <dt>重排救回</dt>
                <dd>{rescued} 条候选的排名被交叉编码器提前</dd>
              </>
            )}
            {/* The only absolute quality number in the pipeline. Everything
                before it is a ranking: the channels are LIMIT n, RRF fuses on
                rank and drops the scores, and the boost pass min-max-normalises
                what is left, so the worst candidate is always 0.0. Ten passages
                come back for every question — this is the row that says whether
                they are ten good ones or ten least-bad ones. */}
            {metrics.retrieval_confidence != null && (
              <>
                <dt>最强证据得分</dt>
                <dd>
                  {metrics.retrieval_confidence.toFixed(3)}
                  <span className="funnel-hint">
                    交叉编码器对最佳候选的绝对打分。低分意味着语料里可能没有能回答
                    这个问题的内容——但它测的是相关性，不是真假：前提为假的问题反而
                    容易拿高分。
                  </span>
                </dd>
              </>
            )}
            {metrics.support_dropped ? (
              <>
                <dt>支持度校验</dt>
                <dd>移除了 {metrics.support_dropped} 条支持度不足的引用</dd>
              </>
            ) : null}
            {turn.askedAt && (
              <>
                <dt>{turn.plan?.asked_at ? "提问时间" : "记录时间"}</dt>
                <dd>{formatDateTime(turn.askedAt)}</dd>
              </>
            )}
            {metrics.degraded && metrics.degraded.length > 0 && (
              <>
                <dt>降级</dt>
                <dd className="funnel-warn">{metrics.degraded.join("、")}</dd>
              </>
            )}
            {/* Both have been recorded since the feature shipped and displayed
                nowhere. They are what makes an old answer diagnosable: without
                them, "why does this six-month-old answer read differently from
                a fresh one" has no answer except guessing. */}
            {(turn.model || metrics.prompt_version) && (
              <>
                <dt>模型 / 提示词</dt>
                <dd className="funnel-version">
                  {[
                    turn.model,
                    metrics.prompt_version,
                    metrics.model_config_version,
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </dd>
              </>
            )}
          </dl>
        </section>

        {rows.length > 0 && (
          <details className="funnel-part funnel-candidates">
            <summary>查看候选段落</summary>
            <p className="funnel-sub">
              {channels.length} 路召回 → RRF 融合 → 元数据调整 → 重排 → 去重与截断
            </p>
            <CandidateTable rows={inEvidence} />
            {rows.length > inEvidence.length && (
              <details className="funnel-all">
                <summary>展开全部 {rows.length} 条候选，含被淘汰的</summary>
                <CandidateTable rows={rows} />
                <p className="funnel-note">
                  <strong>同篇超额</strong>拦的是一篇文档的多个段落，
                  <strong>同信源超额</strong>
                  拦的是一家媒体的多篇报道，<strong>同事件折叠</strong>
                  拦的是多家媒体对同一件事的报道。三者在答案里长得一样，含义完全不同。
                </p>
              </details>
            )}
          </details>
        )}
      </div>
    </details>
  );
}

function CandidateTable({ rows }: { rows: TraceRow[] }) {
  return (
    <div className="table-scroll">
      <table className="table trace-table">
        <thead>
          <tr>
            <th>段落</th>
            <th>稠密</th>
            <th>关键词</th>
            <th>融合</th>
            <th>重排</th>
            <th>结果</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            const outcome = OUTCOMES[row.outcome] ?? OUTCOMES.ranked_out;
            return (
              <tr key={row.chunkId} className={outcome.className}>
                <td>
                  {row.itemId ? (
                    <a href={`/items/${row.itemId}`}>
                      {row.title || "（无标题）"}
                    </a>
                  ) : (
                    row.title || "（无标题）"
                  )}
                  <div className="trace-meta">
                    {row.sourceName}
                    {row.channels && ` · ${row.channels}`}
                  </div>
                  {row.boosts.length > 0 && (
                    <div className="trace-boosts">
                      {row.boosts.map((b) => (
                        <span key={b} className="trace-boost">
                          {BOOSTS[b] ?? b}
                        </span>
                      ))}
                    </div>
                  )}
                </td>
                <td className="trace-num">
                  {rank(row.denseRank)}
                  <div className="trace-score">{score(row.denseScore)}</div>
                </td>
                <td className="trace-num">
                  {rank(row.sparseRank)}
                  <div className="trace-score">{score(row.sparseScore)}</div>
                </td>
                <td className="trace-num">
                  {rank(row.fusedRank)}
                  <div className="trace-score">{score(row.fusedScore)}</div>
                </td>
                <td className="trace-num">
                  {rank(row.rerankRank)}
                  <div className="trace-score">{score(row.rerankScore)}</div>
                </td>
                <td>
                  <span
                    className={`state ${outcome.className}`}
                    title={outcome.hint}
                  >
                    {outcome.label}
                  </span>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
