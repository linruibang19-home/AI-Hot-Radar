import type { Metadata } from "next";
import { AttemptActivity, CachePanel } from "@/features/operations/AttemptActivity";
import { Clock, Notice, OperationsFrame } from "@/features/operations/OperationsFrame";
import { fetchModelOperations, routeLabels } from "@/features/operations/model-operations-api";
import type { ModelOperations } from "@/features/operations/model-operations-api";
import { latencyVerdict } from "@/features/operations/status";
import { RetryRead } from "@/components/ReadFailure";

export const metadata: Metadata = { title: "运维状态 · 问答运行", robots: { index: false, follow: false } };
export const dynamic = "force-dynamic";

const seconds = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 3 });
function duration(milliseconds: number | null) {
  return milliseconds === null ? "—" : `${seconds.format(milliseconds / 1000)} 秒`;
}

function LatencyChart({ latency }: { latency: ModelOperations["latency"] }) {
  const { p50Ms, p95Ms, sloP95Ms } = latency;
  const max = Math.max(p50Ms ?? 0, p95Ms ?? 0, sloP95Ms);
  const rows = [
    { label: "p50 中位耗时", value: p50Ms },
    { label: "p95 整轮耗时", value: p95Ms },
    { label: "p95 告警阈值", value: sloP95Ms },
  ];

  return (
    <dl className="ops-bars">
      {rows.map(({ label, value }) => (
        <div key={label}>
          <dt>
            {label}
            {value !== null && (
              <span aria-hidden="true">
                <i style={{ width: `${100 * value / max}%` }} />
              </span>
            )}
          </dt>
          <dd>{duration(value)}</dd>
        </div>
      ))}
    </dl>
  );
}

function ModelSnapshot({ snapshot }: { snapshot: ModelOperations }) {
  const { primaryModel, standbyModel, generated, cached, latency, windowDays } = snapshot;
  const verdict = latencyVerdict(
    latency.p95Ms === null ? null : latency.p95Ms / 1000,
    latency.samples,
    latency.minimumSamples,
    latency.sloP95Ms / 1000,
  );
  const summary = verdict.tone === "neutral" ? "问答计时样本不足"
    : `问答 p95 为 ${duration(latency.p95Ms)}，${verdict.label}`;
  return (
    <>
      <Notice tone={verdict.tone} title={summary} asOf={snapshot.asOf}>
        近 {windowDays} 天共 {latency.samples} 轮计时样本，含主动刷新，排除缓存复用。
        {verdict.tone !== "neutral" && `告警阈值为 ${duration(latency.sloP95Ms)}。`}
        {verdict.tone === "neutral" && `至少需要 ${latency.minimumSamples} 轮才能判断是否超标。`}
      </Notice>
      <div className="ops-performance">
        <CachePanel counts={snapshot.cacheCounts} days={windowDays} />
        <section aria-labelledby="model-latency">
          <div className="ops-heading">
            <h2 id="model-latency">整轮耗时对比</h2>
            <a href="/ops#latency-stages">查看分阶段耗时 →</a>
          </div>
          <div className="ops-sheet" data-tone={verdict.tone}>
            <LatencyChart latency={latency} />
          </div>
        </section>
      </div>
      <AttemptActivity traces={snapshot.traces} />
      <section aria-labelledby="model-configuration">
        <div className="ops-heading">
          <h2 id="model-configuration">配置与实际出答</h2>
          <a href="/ops">查看模型用量与成本 →</a>
        </div>
        <dl className="ops-sheet ops-pairs">
          <div>
            <dt>最近实际出答</dt>
            <dd>{generated ? <><strong>{generated.model}</strong>
              <span>{routeLabels[generated.route]} · <Clock value={generated.completedAt} /></span></>
              : `近 ${windowDays} 天暂无可核实记录`}</dd>
          </div>
          <div><dt>配置主用</dt><dd>{primaryModel ?? "待确认"}</dd></div>
          <div><dt>配置备用</dt><dd>{standbyModel ?? (primaryModel ? "未配置备用模型" : "生成配置待确认")}</dd></div>
          {cached && (
            <div><dt>最近缓存复用</dt><dd>
              {cached.originalModel ? `原答案模型 ${cached.originalModel}` : "原答案模型未记录"}
              <span><Clock value={cached.completedAt} /></span>
            </dd></div>
          )}
        </dl>
      </section>
    </>
  );
}

export default async function ModelOperationsPage() {
  const result = await fetchModelOperations();
  return (
    <OperationsFrame page="models">
      {result.state === "ready" ? <ModelSnapshot snapshot={result.snapshot} /> : (
        <Notice tone="neutral" title="暂时无法读取模型运行数据" action={<RetryRead />} />
      )}
    </OperationsFrame>
  );
}
