import type { Metadata } from "next";
import { Clock, Notice, OperationsFrame } from "@/features/operations/OperationsFrame";
import { fetchSourceOperations, runtimeLabels } from "@/features/operations/source-operations-api";
import type { SourceObservation, SourceOperations } from "@/features/operations/source-operations-api";
import { retrySourceSnapshot } from "./actions";
import { SourceRetryButton } from "./SourceRetryButton";

export const metadata: Metadata = { title: "运维状态 · 采集", robots: { index: false, follow: false } };
export const dynamic = "force-dynamic";

const views = {
  attention: "需关注",
  all: "全部",
  paused: "已暂停",
} as const;
type View = keyof typeof views;

function sourceGroup(source: SourceObservation) {
  if (!source.effectiveEnabled) return "paused";
  const run = source.latestRun;
  if (source.runtimeState !== "ACTIVE" || run?.status !== "SUCCESS" || run.rejected > 0) {
    return "attention";
  }
  return "normal";
}

function pollLabel(run: SourceObservation["latestRun"]) {
  if (!run) return "暂无调度记录";
  if (run.status === "FAILED") return "轮询失败";
  if (run.rejected > 0) return "本轮有正文被拒";
  if (run.discovered === 0) return "无新内容";
  return "轮询完成";
}

function SourceRow({ source }: { source: SourceObservation }) {
  const { latestRun, fulltext24h, lastSuccessAt } = source;
  const runtime = runtimeLabels[source.runtimeState];
  const badge = source.effectiveEnabled ? runtime : { label: "已暂停", tone: "neutral" };
  return (
    <details id={`source-${source.id}`}>
      <summary>
        <span className="ops-source-name"><strong>{source.name}</strong><span>{source.organization} · {source.priority}</span></span>
        <span className="ops-status" data-tone={badge.tone}>{badge.label}</span>
        <span className="ops-source-time" data-tone={latestRun?.status === "FAILED" ? "danger" : undefined}>
          {pollLabel(latestRun)}
        </span>
        <span className="ops-last-success">最近成功 {lastSuccessAt ? <Clock value={lastSuccessAt} /> : "暂无记录"}</span>
      </summary>
      <div className="ops-source-detail">
        {latestRun && (
          <>
            <p>最近已结束的调度轮询 · <Clock value={latestRun.finishedAt} /></p>
            {latestRun.status === "SUCCESS" && (
              <dl className="ops-profile">
                <div><dt>发现</dt><dd>{latestRun.discovered}</dd></div>
                <div><dt>正文通过</dt><dd>{latestRun.accepted}</dd></div>
                <div><dt>正文拒绝</dt><dd>{latestRun.rejected}</dd></div>
                <div><dt>入库或更新</dt><dd>{latestRun.persisted}</dd></div>
              </dl>
            )}
          </>
        )}
        <p>近 24 小时全文门禁 · 按记录计数，含调度和手动采集</p>
        <dl className="ops-profile">
          <div><dt>通过</dt><dd>{fulltext24h.accepted}</dd></div>
          <div><dt>仅元数据</dt><dd>{fulltext24h.metadataOnly}</dd></div>
          <div><dt>拒绝</dt><dd>{fulltext24h.rejected}</dd></div>
        </dl>
      </div>
    </details>
  );
}

function SourceSnapshot({ snapshot, view, stale }: { snapshot: SourceOperations; view: View; stale: boolean }) {
  const rows = snapshot.sources.map((source) => ({ source, group: sourceGroup(source) }));
  const counts = {
    attention: rows.filter(({ group }) => group === "attention").length,
    all: rows.length,
    paused: rows.filter(({ group }) => group === "paused").length,
  };
  const visible = view === "all" ? rows : rows.filter(({ group }) => group === view);
  const normal = rows.length - counts.attention - counts.paused;
  return (
    <>
      {!stale && (
        <Notice asOf={snapshot.asOf}
          tone={counts.attention ? "warning" : normal ? "healthy" : "neutral"}
          title={counts.attention ? `${counts.attention} 个信源需关注` : normal ? "启用信源轮询正常" : "暂无启用信源"} />
      )}
      <section className="ops-source-health" aria-labelledby="source-observations">
        <div className="ops-heading">
          <h2 id="source-observations">采集记录</h2>
          {rows.length > 0 && <span>正常 {normal} · 需关注 {counts.attention} · 已暂停 {counts.paused}</span>}
        </div>
        {rows.length > 0 && (
          <div className="ops-segments" aria-hidden="true">
            {normal > 0 && <i data-tone="healthy" style={{ flexGrow: normal }} />}
            {counts.attention > 0 && <i data-tone="warning" style={{ flexGrow: counts.attention }} />}
            {counts.paused > 0 && <i data-tone="neutral" style={{ flexGrow: counts.paused }} />}
          </div>
        )}
        <nav className="ops-filters" aria-label="筛选信源">
          {(Object.keys(views) as View[]).map((key) => (
            <a key={key} href={`?view=${key}`} aria-current={key === view ? "page" : undefined}>
              {views[key]} <span>{counts[key]}</span>
            </a>
          ))}
        </nav>
        {visible.length > 0 ? (
          <div className="ops-sheet ops-source-list">
            {visible.map(({ source }) => <SourceRow key={source.id} source={source} />)}
          </div>
        ) : (
          <p>{rows.length === 0 ? "暂无登记信源" : view === "paused" ? "暂无暂停的信源" : "暂无需关注的信源"}</p>
        )}
      </section>
    </>
  );
}

export default async function SourceOperationsPage(
  { searchParams }: { searchParams: Promise<{ view?: string | string[] }> },
) {
  const { view } = await searchParams;
  const current = view === "all" || view === "paused" ? view : "attention";
  const result = await fetchSourceOperations();
  return (
    <OperationsFrame page="sources">
      {result.state !== "ready" && (
        <Notice tone="warning" title="暂时无法读取信源数据"
          action={<form action={retrySourceSnapshot}><SourceRetryButton /></form>}>
          {result.state === "stale"
            ? <>显示上次成功快照 · <Clock value={result.snapshot.asOf} /></>
            : "暂无可用快照"}
        </Notice>
      )}
      {result.state !== "unavailable" && (
        <SourceSnapshot snapshot={result.snapshot} view={current} stale={result.state === "stale"} />
      )}
    </OperationsFrame>
  );
}
