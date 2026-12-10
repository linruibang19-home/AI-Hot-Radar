import type { Metadata } from "next";
import { OperationsFrame } from "@/features/operations/OperationsFrame";
import { readOperationsAuthorization } from "@/features/operations/session";
import { Stats } from "@/features/operations/Stats";
import { fetchModelOperations, routeLabels } from "@/features/operations/model-operations-api";
import type { ModelOperations } from "@/features/operations/model-operations-api";
import { latencyVerdict } from "@/features/operations/status";
import { formatShortDateTime } from "@/lib/datetime";

export const metadata: Metadata = { title: "模型运行", robots: { index: false, follow: false } };
export const dynamic = "force-dynamic";

function Clock({ value }: { value: string }) {
  return <time dateTime={value}>{formatShortDateTime(value)}</time>;
}

const seconds = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 3 });
function duration(milliseconds: number | null) {
  return milliseconds === null ? "—" : `${seconds.format(milliseconds / 1000)} 秒`;
}

function ModelSnapshot({ snapshot }: { snapshot: ModelOperations }) {
  const { primaryModel, standbyModel, standbyDailyLimit, generated, cached, latency, windowDays } = snapshot;
  const verdict = latencyVerdict(
    latency.p95Ms === null ? null : latency.p95Ms / 1000,
    latency.samples,
    latency.minimumSamples,
    latency.sloP95Ms / 1000,
  );
  let standbyNote = "当前主用生成配置未读到";
  if (standbyModel && standbyDailyLimit !== null) {
    standbyNote = `问答备用上限每日 ${standbyDailyLimit} 次`;
  } else if (primaryModel) {
    standbyNote = "当前生成配置未启用备用模型";
  }

  return (
    <>
      <section className="ops-panel" aria-labelledby="model-configuration">
        <h2 id="model-configuration">配置与实际出答</h2>
        <Stats items={[
          { label: "配置主用", value: primaryModel ?? "待确认", note: "运行中的生成配置" },
          { label: "配置备用", value: standbyModel ?? "—", note: standbyNote },
          {
            label: "最近实际出答",
            value: generated?.model ?? "暂无可核实记录",
            note: generated
              ? <>{routeLabels[generated.route]} · <Clock value={generated.completedAt} /></>
              : `近 ${windowDays} 天的非缓存生成回答`,
          },
        ]} />
        {cached && (
          <p>
            最近缓存复用 <Clock value={cached.completedAt} />
            {cached.originalModel ? ` · 原答案模型 ${cached.originalModel}` : " · 原答案模型未记录"}
          </p>
        )}
      </section>
      <section className="ops-panel" aria-labelledby="model-latency">
        <div className="ops-section-heading">
          <h2 id="model-latency">问答整轮耗时</h2>
          <span className="ops-status" data-tone={verdict.tone}>{verdict.label}</span>
        </div>
        <p>近 {windowDays} 天内未命中缓存且记录整轮耗时的问答。</p>
        <Stats items={[
          { label: "p50", value: duration(latency.p50Ms), note: "整轮耗时中位数" },
          { label: "p95", value: duration(latency.p95Ms), note: `告警阈值 ${duration(latency.sloP95Ms)}` },
          { label: "计时样本", value: latency.samples, note: `认定超标至少需 ${latency.minimumSamples} 轮` },
        ]} />
        <p><a href="/ops">查看模型用量与成本</a></p>
      </section>
    </>
  );
}

export default async function ModelOperationsPage() {
  const result = await fetchModelOperations(await readOperationsAuthorization());
  return (
    <OperationsFrame page="models" forbidden={result.state === "forbidden"}>
      <header className="ops-header">
        <h1 id="operations-page-title">模型运行</h1>
        {result.state === "ready" && <p>数据读取于 <Clock value={result.snapshot.asOf} /></p>}
      </header>
      {result.state === "ready" ? <ModelSnapshot snapshot={result.snapshot} /> : (
        <section className="ops-panel">
          <h2>暂时无法读取模型运行数据</h2>
        </section>
      )}
    </OperationsFrame>
  );
}
