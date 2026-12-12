import type { Metadata } from "next";
import { OperationsFrame } from "@/features/operations/OperationsFrame";
import { fetchSourceOperations, runtimeLabels } from "@/features/operations/source-operations-api";
import type { SourceObservation, SourceOperations } from "@/features/operations/source-operations-api";
import { formatShortDateTime } from "@/lib/datetime";
import { retrySourceSnapshot } from "./actions";
import { SourceRetryButton } from "./SourceRetryButton";

export const metadata: Metadata = { title: "信源健康", robots: { index: false, follow: false } };
export const dynamic = "force-dynamic";

const views = {
  attention: "需关注",
  all: "全部",
  paused: "已暂停",
} as const;
type View = keyof typeof views;

function Clock({ value }: { value: string }) {
  return <time dateTime={value}>{formatShortDateTime(value)}</time>;
}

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
        <span className="ops-source-time">{pollLabel(latestRun)}</span>
      </summary>
      <div className="ops-source-detail">
        <p>最近成功 · {lastSuccessAt ? <Clock value={lastSuccessAt} /> : "暂无记录"}</p>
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

function SourceSnapshot({ snapshot, view }: { snapshot: SourceOperations; view: View }) {
  const rows = snapshot.sources.map((source) => ({ source, group: sourceGroup(source) }));
  const counts = {
    attention: rows.filter(({ group }) => group === "attention").length,
    all: rows.length,
    paused: rows.filter(({ group }) => group === "paused").length,
  };
  const visible = view === "all" ? rows : rows.filter(({ group }) => group === view);
  return (
    <section className="ops-panel ops-source-health" aria-labelledby="source-observations">
      <h2 id="source-observations">采集记录</h2>
      <nav className="ops-filters" aria-label="筛选信源">
        {(Object.keys(views) as View[]).map((key) => (
          <a key={key} href={`?view=${key}`} aria-current={key === view ? "page" : undefined}>
            {views[key]} <span>{counts[key]}</span>
          </a>
        ))}
      </nav>
      {visible.length > 0 ? (
        <div className="ops-source-list">
          {visible.map(({ source }) => <SourceRow key={source.id} source={source} />)}
        </div>
      ) : (
        <p>{rows.length === 0 ? "暂无登记信源" : view === "paused" ? "暂无暂停的信源" : "暂无需关注的信源"}</p>
      )}
    </section>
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
      <header className="ops-header">
        <h1 id="operations-page-title">信源健康</h1>
        {result.state === "ready" && <p>数据读取于 <Clock value={result.snapshot.asOf} /></p>}
      </header>
      {result.state !== "ready" && (
        <section className="ops-panel ops-source-read-notice" aria-labelledby="source-read-status">
          <div role="status">
            <h2 id="source-read-status">暂时无法读取信源数据</h2>
            <p>{result.state === "stale"
              ? <>显示上次成功快照 · <Clock value={result.snapshot.asOf} /></>
              : "暂无可用快照"}</p>
          </div>
          <form action={retrySourceSnapshot}>
            <SourceRetryButton />
          </form>
        </section>
      )}
      {result.state !== "unavailable" && <SourceSnapshot snapshot={result.snapshot} view={current} />}
    </OperationsFrame>
  );
}
