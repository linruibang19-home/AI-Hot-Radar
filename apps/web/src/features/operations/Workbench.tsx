import type { ReactNode } from "react";
import {
  deployment,
  historicalEvaluation,
  modelRun,
  previewAsOf,
  siteSummary,
  sources,
} from "./preview-data";
import { latencyVerdict, modelVerdict, releaseVerdict, sourceVerdict } from "./status";
import type { Tone } from "./status";

export const pages = {
  index: "生产概览",
  quality: "问答验收",
  models: "模型运行",
  sources: "信源健康",
} as const;

export type WorkbenchPage = keyof typeof pages;

const number = new Intl.NumberFormat("zh-CN");
const percent = new Intl.NumberFormat("zh-CN", { style: "percent", minimumFractionDigits: 1 });
const dateTime = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});
const timestamp = (value: string) => dateTime.format(new Date(value));

const generation = modelVerdict(modelRun.primary, modelRun.standby, modelRun.lastSuccessful);
const latency = latencyVerdict(modelRun.p95Seconds, modelRun.samples, modelRun.minimumSamples, modelRun.alertAt);
const acceptance = releaseVerdict(deployment, historicalEvaluation.profile, historicalEvaluation.passed);
const sourceRows = sources.map((source) => ({ ...source, verdict: sourceVerdict(source) }));
const attentionCount = sourceRows.filter(({ verdict }) => verdict.group === "attention").length;
const pausedCount = sourceRows.filter(({ verdict }) => verdict.group === "paused").length;

function Status({ children, tone }: { children: ReactNode; tone: Tone }) {
  return <span className="ops-status" data-tone={tone}>{children}</span>;
}

function Stats({ items }: { items: { label: string; value: ReactNode; note: string }[] }) {
  return (
    <dl className="ops-stats">
      {items.map(({ label, value, note }) => (
        <div className="ops-stat" key={label}>
          <dt>{label}</dt>
          <dd>{value}</dd>
          <dd className="ops-stat-note">{note}</dd>
        </div>
      ))}
    </dl>
  );
}

function Overview() {
  return (
    <>
      <section className="ops-panel" aria-labelledby="ops-attention-heading">
        <h2 id="ops-attention-heading">优先查看</h2>
        <div className="ops-actions">
          <a href="models.html#failover">
            <Status tone={generation.tone}>{generation.label}</Status>
            <span><strong>主用模型限流，备用模型已出答</strong><span>MiniMax 返回 429，最新成功记录来自 DeepSeek</span></span>
            <span className="ops-action-label">模型运行 <span aria-hidden="true">→</span></span>
          </a>
          <a href="quality.html#profiles">
            <Status tone={acceptance.tone}>{acceptance.label}</Status>
            <span><strong>当前问答配置缺少对应的验收记录</strong><span>可查历史评测使用的模型与语料日期</span></span>
            <span className="ops-action-label">问答验收 <span aria-hidden="true">→</span></span>
          </a>
          <a href="sources.html#source-paddle">
            <Status tone="warning">采集异常</Status>
            <span><strong>{attentionCount} 个样例信源需要关注</strong><span>InfoQ 中文已隔离，PaddlePaddle 发现条目但全文未通过</span></span>
            <span className="ops-action-label">信源健康 <span aria-hidden="true">→</span></span>
          </a>
        </div>
      </section>
      <section aria-labelledby="ops-services-heading">
        <h2 id="ops-services-heading">关键链路</h2>
        <Stats items={[
          { label: "采集", value: number.format(siteSummary.successfulCrawls), note: "近 1 小时内成功的信源轮询次数" },
          { label: "报告", value: "已生成", note: `最近一份 · ${timestamp(siteSummary.reportAt)}` },
          { label: "问答", value: generation.label, note: modelRun.lastSuccessful },
          { label: "备份", value: "已校验", note: `${timestamp(siteSummary.backupAt)} 的备份 · SHA-256` },
        ]} />
      </section>
    </>
  );
}

function Quality() {
  const baseline = historicalEvaluation;
  return (
    <>
      <section className="ops-panel" id="profiles" aria-labelledby="ops-profiles-heading">
        <div className="ops-section-heading">
          <h2 id="ops-profiles-heading">当前配置验收</h2>
          <Status tone={acceptance.tone}>{acceptance.label}</Status>
        </div>
        <p>现有评测使用 DeepSeek，样例中的主用模型为 MiniMax。要确认当前版本的质量，需要用对应的配置重跑验收。</p>
        <dl className="ops-profile">
          <div><dt>发布版本</dt><dd><code>{deployment.release}</code></dd></div>
          <div><dt>配置主模型</dt><dd>{deployment.generator}</dd></div>
          <div><dt>提示词版本</dt><dd>{deployment.prompt ?? "待核对"}</dd></div>
          <div><dt>检索配置</dt><dd>{deployment.retrieval ?? "待核对"}</dd></div>
        </dl>
      </section>
      <section className="ops-panel" aria-labelledby="ops-baseline-heading">
        <div className="ops-section-heading">
          <h2 id="ops-baseline-heading">历史评测基线</h2>
          <Status tone={baseline.passed ? "healthy" : "danger"}>{baseline.passed ? "历史基线通过" : "历史基线未通过"}</Status>
        </div>
        <p>{baseline.profile.generator} · {baseline.questions} 道题 · {number.format(baseline.items)} 条内容 · 语料截至 {baseline.cutoff}</p>
        <Stats items={[
          { label: "证据召回率", value: percent.format(baseline.recall), note: "主集 Recall@20" },
          { label: "事实句引用完整性", value: percent.format(baseline.coverage), note: "按历史评测口径" },
          { label: "段落支持达标率", value: percent.format(baseline.support), note: "按历史评测口径" },
        ]} />
      </section>
    </>
  );
}

function Models() {
  return (
    <>
      <section className="ops-panel" id="failover" aria-labelledby="ops-failover-heading">
        <div className="ops-section-heading">
          <h2 id="ops-failover-heading">最近一次备用出答</h2>
          <Status tone={generation.tone}>{generation.label}</Status>
        </div>
        <p>主用模型在 {timestamp(modelRun.failedAt)} 触发限流，随后有备用模型出答成功的记录。</p>
        <Stats items={[
          { label: "配置主用", value: modelRun.primary, note: "首选生成模型" },
          { label: "实际出答", value: modelRun.lastSuccessful, note: "最近的成功记录" },
          { label: "主用模型错误", value: `HTTP ${modelRun.httpStatus}`, note: `供应商错误码 ${modelRun.providerCode}` },
        ]} />
      </section>
      <section className="ops-panel" aria-labelledby="ops-latency-heading">
        <div className="ops-section-heading">
          <h2 id="ops-latency-heading">问答耗时</h2>
          <Status tone={latency.tone}>{latency.label}</Status>
        </div>
        <p>近 30 天共 {modelRun.samples} 次问答，达到最小样本要求 {modelRun.minimumSamples} 次。</p>
        <Stats items={[
          { label: "整轮 p95", value: `${modelRun.p95Seconds} 秒`, note: "按整轮请求统计" },
          { label: "告警阈值", value: `${modelRun.alertAt} 秒`, note: "超出时标记运行异常" },
          { label: "产品目标", value: `${modelRun.target} 秒`, note: "用于评估体验改进" },
        ]} />
      </section>
    </>
  );
}

const sourceFilters = [
  { key: "attention", label: "需关注", count: attentionCount },
  { key: "all", label: "全部", count: sourceRows.length },
  { key: "paused", label: "已暂停", count: pausedCount },
] as const;

function Sources() {
  return (
    <section className="ops-panel ops-sources" aria-labelledby="ops-sources-heading">
      <h2 id="ops-sources-heading">采集记录</h2>
      <p>选择信源查看最近一次轮询的发现、正文门禁和入库结果。</p>
      {sourceFilters.map(({ key }) => (
        <input className="ops-filter" key={key} type="radio" name="ops-source-filter"
          id={`ops-filter-${key}`} defaultChecked={key === "attention"} />
      ))}
      <div className="ops-filters">
        {sourceFilters.map(({ key, label, count }) => (
          <label key={key} htmlFor={`ops-filter-${key}`}>{label} <span>{count}</span></label>
        ))}
      </div>
      <div className="ops-source-list">
        {sourceRows.map((source) => (
          <details data-group={source.verdict.group} key={source.id} id={`source-${source.id}`}>
            <summary>
              <span className="ops-source-name"><strong>{source.name}</strong><span>{source.priority} · {source.type}</span></span>
              <span className="ops-source-config">{source.configured ? "配置启用" : "配置暂停"}</span>
              <Status tone={source.verdict.tone}>{source.verdict.label}</Status>
              <span className="ops-source-time">{source.checkedAt ? timestamp(source.checkedAt) : "时间未记录"}</span>
            </summary>
            <div className="ops-source-detail">
              <p>{source.note}</p>
              {source.run && (
                <dl className="ops-profile">
                  <div><dt>发现条目</dt><dd>{source.run.discovered}</dd></div>
                  <div><dt>尝试取正文</dt><dd>{source.run.attempted}</dd></div>
                  <div><dt>通过正文门禁</dt><dd>{source.run.accepted}</dd></div>
                  <div><dt>新增入库</dt><dd>{source.run.inserted ?? "未记录"}</dd></div>
                </dl>
              )}
            </div>
          </details>
        ))}
      </div>
    </section>
  );
}

const views = { index: Overview, quality: Quality, models: Models, sources: Sources };

export function Workbench({ page }: { page: WorkbenchPage }) {
  const Page = views[page];
  return (
    <div className="ops-workbench">
      <a className="ops-skip" href="#workbench-main">跳到正文</a>
      <aside className="ops-nav">
        <a className="ops-brand" href="index.html">AI HOT RADAR</a>
        <p>运维工作台</p>
        <nav aria-label="运维工作台">
          {(Object.keys(pages) as WorkbenchPage[]).map((key) => (
            <a key={key} href={`${key}.html`} aria-current={page === key ? "page" : undefined}>{pages[key]}</a>
          ))}
        </nav>
      </aside>
      <main id="workbench-main" className="ops-main">
        <header className="ops-header">
          <h1>{pages[page]}</h1>
          <p>离线样例 · {timestamp(previewAsOf)}（北京时间）</p>
        </header>
        <Page />
      </main>
    </div>
  );
}
