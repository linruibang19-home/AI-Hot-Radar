import { cacheLabels, resultLabels, stageLabels } from "./model-operations-api";
import type { AttemptTrace, CacheCounts } from "./model-operations-api";
import { TraceFilter } from "./TraceFilter";
import "./attempt-activity.css";

const modes = ["exact", "semantic", "miss", "refresh"] as const;
const timestamp = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
});

function elapsed(ms: number | null | undefined) {
  if (ms == null) return "—";
  return ms < 1000 ? `${ms} ms` : `${Number((ms / 1000).toFixed(3))} s`;
}

export function CachePanel({ counts, days }: { counts?: CacheCounts; days: number }) {
  const { exact = 0, semantic = 0, miss = 0 } = counts ?? {};
  const hits = exact + semantic;
  const samples = hits + miss;
  return (
    <section aria-labelledby="cache-rate">
      <div className="ops-heading">
        <h2 id="cache-rate">答案缓存命中率</h2>
        <span>近 {days} 天</span>
      </div>
      <div className="ops-sheet ops-cache">
        {!counts ? <p>当前服务尚未提供缓存分类统计。</p> : <>
          <div className="ops-rate">
            <strong>{samples ? `${(hits * 100 / samples).toFixed(1)}%` : "—"}</strong>
            <span>{samples ? `${hits} / ${samples} 轮命中` : "暂无可统计的缓存读取"}</span>
          </div>
          {samples > 0 && (
            <div className="ops-distribution" aria-hidden="true">
              {modes.filter(key => key !== "refresh" && counts[key] > 0).map(key => (
                <span key={key} data-mode={key} style={{ flexGrow: counts[key] }} />
              ))}
            </div>
          )}
          <dl className="ops-cache-legend">
            {modes.map(key => <div key={key} data-mode={key}>
              <dt>{cacheLabels[key]}</dt><dd>{counts[key]}</dd>
            </div>)}
          </dl>
          <p>主动刷新不计入命中率。另有 {counts.legacy} 轮旧记录、{counts.unknown} 轮无缓存标记，均未计入。</p>
        </>}
      </div>
    </section>
  );
}

function StageChart({ trace }: { trace: AttemptTrace }) {
  const { stages } = trace;
  const keys = (Object.keys(stageLabels) as (keyof typeof stageLabels)[])
    .filter(key => stages[key] !== undefined);
  if (!keys.length) return <p>本轮没有分阶段计时。</p>;
  // Retrieval is an aggregate. Its children can overlap. Never stack the durations.
  const scale = Math.max(1, trace.totalMs ?? 0, ...keys.map(key => stages[key]!));
  const parts = new Set(["plan", "embed", "dense", "sparse", "temporal", "fuse", "rerank", "select", "parent"]);
  const groups = [
    { title: "本轮计时", fields: keys.filter(key => !parts.has(key)) },
    { title: "检索明细", fields: keys.filter(key => parts.has(key)) },
  ];
  return (
    <div className="stage-groups" aria-label="本轮各阶段耗时">
      {groups.map(({ title, fields }) => {
        if (!fields.length) return null;
        const peak = Math.max(...fields.map(key => stages[key]!));
        return (
          <div key={title}>
            <h3>{title}</h3>
            <dl className="ops-stage-chart">
              {fields.map(key => (
                <div key={key} data-peak={peak > 0 && stages[key] === peak}>
                  <dt>{stageLabels[key]}</dt>
                  <dd>
                    <span aria-hidden="true"><i style={{ width: `${100 * stages[key]! / scale}%` }} /></span>
                    {elapsed(stages[key])}
                  </dd>
                </div>
              ))}
            </dl>
          </div>
        );
      })}
    </div>
  );
}

function groupOf({ mode }: AttemptTrace) {
  if (mode === "exact" || mode === "semantic") return "hit";
  if (mode === "miss" || mode === "refresh") return "fresh";
  return "other";
}

function hasIssue({ status }: AttemptTrace) {
  return status === "failed" || status === "refused";
}

function Attempt({ trace, longest }: { trace: AttemptTrace; longest: number }) {
  const { mode, status, stages, completedAt, totalMs, candidates, queryId, originId } = trace;
  const hit = groupOf(trace) === "hit";
  return (
    <details className="ops-attempt" data-group={groupOf(trace)} data-issue={hasIssue(trace)}>
      <summary>
        <time dateTime={completedAt}>{timestamp.format(new Date(completedAt))}</time>
        <span data-mode={mode}>{cacheLabels[mode]}</span>
        <span data-result={status}>{resultLabels[status]}</span>
        <span className="ops-mini-time"><span className="sr-only">检索 </span>{elapsed(stages.retrieval)}</span>
        <span className="ops-mini-time"><span className="sr-only">生成 </span>{elapsed(stages.generate)}</span>
        <span className="ops-mini-time"><span className="sr-only">支持度核验 </span>{elapsed(stages.support)}</span>
        <strong className="ops-attempt-total">
          <span className="sr-only">整轮 </span>{elapsed(totalMs)}
          {totalMs !== null && <span aria-hidden="true">
            <i style={{ width: `${100 * totalMs / longest}%` }} />
          </span>}
        </strong>
      </summary>
      <div className="ops-attempt-detail">
        <div className="ops-attempt-links">
          <b>{candidates === null ? "候选数未记录" : `本轮候选 ${candidates} 条`}</b>
          {hit && (originId
            ? <a href={`/ask/${originId}`}>查看原始检索记录 →</a>
            : <span>原始检索记录不可用</span>)}
          {queryId && <a href={`/ask/${queryId}`}>查看本轮问答 →</a>}
        </div>
        <StageChart trace={trace} />
        {hit && <p>本轮复用了答案。原始检索与生成耗时不计入本轮。</p>}
        {mode === "refresh" && <p>本轮主动跳过答案缓存，重新检索。</p>}
        {mode === "legacy" && <p>这条旧记录无法区分未命中和主动刷新。</p>}
        {stages.retrieval !== undefined && <p>检索合计包含召回、融合和重排等步骤，各项不能重复相加。深色标出各组耗时最长的步骤。</p>}
      </div>
    </details>
  );
}

export function AttemptActivity({ traces }: { traces?: AttemptTrace[] }) {
  const longest = Math.max(1, ...(traces ?? []).map(row => row.totalMs ?? 0));
  return (
    <section aria-labelledby="attempt-history">
      <div className="ops-heading">
        <h2 id="attempt-history">问答追踪 <span lang="en">Agent Trace</span></h2>
        {traces && traces.length > 0 && <span>最近 {traces.length} 轮 · 北京时间 · 展开查看明细</span>}
      </div>
      <div className="ops-sheet ops-attempts">
        {traces?.length ? <TraceFilter counts={{
          all: traces.length,
          hit: traces.filter(row => groupOf(row) === "hit").length,
          fresh: traces.filter(row => groupOf(row) === "fresh").length,
          issue: traces.filter(hasIssue).length,
        }}>
          <div className="ops-attempt-columns" aria-hidden="true">
            <span>完成时间</span><span>缓存</span><span>结果</span>
            <span>检索</span><span>生成</span><span>支持度核验</span>
            <span title="条长按列表中最长的一轮换算">整轮</span>
          </div>
          {traces.map((trace, index) => (
            <Attempt key={trace.queryId ?? index} trace={trace} longest={longest} />
          ))}
        </TraceFilter> : <p>{traces ? "统计期内暂无问答记录。" : "当前服务尚未提供追踪记录。"}</p>}
      </div>
    </section>
  );
}
