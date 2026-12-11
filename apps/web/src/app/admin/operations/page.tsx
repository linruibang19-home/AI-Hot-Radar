import type { Metadata } from "next";
import { OperationsFrame } from "@/features/operations/OperationsFrame";
import { formatShortDateTime } from "@/lib/datetime";
import { backupStatus, fetchOperationsOverview, ragStatus } from "@/features/operations/overview-api";
import type { OverviewSnapshot } from "@/features/operations/overview-api";
import { Stats } from "@/features/operations/Stats";

export const metadata: Metadata = {
  title: "生产概览",
  robots: { index: false, follow: false },
};
export const dynamic = "force-dynamic";

function Clock({ value }: { value: string }) {
  return <time dateTime={value}>{formatShortDateTime(value)}</time>;
}

export default async function OperationsOverviewPage() {
  const result = await fetchOperationsOverview();
  return (
    <OperationsFrame page="overview">
      <header className="ops-header">
        <h1 id="operations-page-title">生产概览</h1>
        {result.state === "ready" && <p>数据读取于 <Clock value={result.snapshot.asOf} /></p>}
      </header>
      {result.state === "ready" ? (
        <Overview snapshot={result.snapshot} />
      ) : (
        <div className="ops-panel">
          <h2>暂时无法读取运行数据</h2>
        </div>
      )}
    </OperationsFrame>
  );
}

function Overview({ snapshot }: { snapshot: OverviewSnapshot }) {
  const { crawl, dailyReport, rag, backup } = snapshot;
  const backupFailed = backup?.checksumStatus === "FAILED";
  return (
    <>
      {(crawl.failed > 0 || rag?.status === "FAILED" || backupFailed) && (
        <section className="ops-panel" aria-labelledby="production-attention">
          <h2 id="production-attention">优先查看</h2>
          {crawl.failed > 0 && <p>近 1 小时有 {crawl.failed} 次调度轮询失败。 <a href="/admin/operations/sources">查看信源健康</a></p>}
          {rag?.status === "FAILED" && <p>最近一轮问答失败。 <a href="/admin/operations/models">查看模型运行</a></p>}
          {backupFailed && <p>最近一份数据库备份的 SHA‑256 校验失败。</p>}
        </section>
      )}
      <section aria-labelledby="production-links">
        <h2 id="production-links">关键链路</h2>
        <Stats items={[
          {
            label: "采集",
            value: crawl.latestCompletedAt ? `${crawl.succeeded} 次成功` : "无完成记录",
            note: crawl.latestCompletedAt
              ? <>近 1 小时调度轮询 · {crawl.failed} 次失败 · 最近完成 <Clock value={crawl.latestCompletedAt} /></>
              : "近 1 小时内的调度轮询",
          },
          {
            label: "日报",
            value: dailyReport ? <a href={`/reports/daily/${dailyReport.periodKey}`}>{dailyReport.periodKey}</a> : "暂无已发布日报",
            note: dailyReport
              ? dailyReport.publishedAt ? <>发布时间 <Clock value={dailyReport.publishedAt} /></> : "发布时间未记录"
              : "仅统计已发布日报",
          },
          {
            label: "最近一轮问答",
            value: rag ? rag.cacheReplay ? "复用历史答案" : ragStatus[rag.status] : "暂无完成记录",
            note: rag
              ? <><Clock value={rag.completedAt} />{rag.model && rag.status === "ANSWERED" ? ` · ${rag.model}` : ""}</>
              : "等待完成的问答记录",
          },
          {
            label: "备份 SHA‑256",
            value: backupStatus[backup?.checksumStatus ?? "UNVERIFIED"],
            note: backup?.backupAt
              ? <>最近备份 <Clock value={backup.backupAt} /></>
              : backup ? "暂无备份记录" : "暂无校验记录",
          },
        ]} />
      </section>
    </>
  );
}
