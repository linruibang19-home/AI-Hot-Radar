import type { Metadata } from "next";
import { headers } from "next/headers";
import { fetchSourceOperations, runtimeLabels } from "@/features/operations/source-operations-api";
import type { SourceObservation, SourceOperations } from "@/features/operations/source-operations-api";
import { formatShortDateTime } from "@/lib/datetime";
import "@/features/operations/workbench.css";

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

function setting(enabled: boolean) {
  return enabled ? "启用" : "暂停";
}

function SourceRow({ source }: { source: SourceObservation }) {
  const { latestRun, fulltext24h, lastSuccessAt, operatorEnabled } = source;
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
        <dl className="ops-profile">
          <div><dt>登记配置</dt><dd>{setting(source.configuredEnabled)}</dd></div>
          <div><dt>运维覆盖</dt><dd>{operatorEnabled === null ? "跟随登记" : setting(operatorEnabled)}</dd></div>
          <div><dt>实际启停</dt><dd>{setting(source.effectiveEnabled)}</dd></div>
          <div><dt>记录的运行状态</dt><dd>{runtime.label}</dd></div>
          <div><dt>采集方式</dt><dd>{source.profile}</dd></div>
          <div><dt>最近成功</dt><dd>{lastSuccessAt ? <Clock value={lastSuccessAt} /> : "—"}</dd></div>
        </dl>
        {latestRun && (
          <>
            <p>最近已结束的调度轮询 · <Clock value={latestRun.finishedAt} />
              {latestRun.httpStatus !== null && ` · HTTP ${latestRun.httpStatus}`}
              {latestRun.errorCode && <> · <code>{latestRun.errorCode}</code></>}
            </p>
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
    <section className="ops-panel" aria-labelledby="source-observations">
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
  const result = await fetchSourceOperations((await headers()).get("authorization"));
  return (
    <section className="ops-surface ops-main ops-live ops-source-health" aria-labelledby="source-operations-title">
      <header className="ops-header">
        <h1 id="source-operations-title">信源健康</h1>
        {result.state === "ready" && <p>数据读取于 <Clock value={result.snapshot.asOf} /></p>}
      </header>
      {result.state === "ready" ? <SourceSnapshot snapshot={result.snapshot} view={current} /> : (
        <section className="ops-panel">
          <h2>{result.state === "forbidden" ? "需要运维只读权限" : "暂时无法读取信源数据"}</h2>
        </section>
      )}
    </section>
  );
}
