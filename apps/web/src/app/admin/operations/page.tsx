import type { Metadata } from "next";
import type { ReactNode } from "react";
import { Clock, Notice, OperationsFrame } from "@/features/operations/OperationsFrame";
import { backupStatus, fetchOperationsOverview, ragStatus, recentTurn } from "@/features/operations/overview-api";
import type { OverviewSnapshot } from "@/features/operations/overview-api";
import type { Tone } from "@/features/operations/status";
import { retryOverview } from "./actions";
import { SourceRetryButton } from "./sources/SourceRetryButton";

export const metadata: Metadata = { title: "运维状态 · 概览", robots: { index: false, follow: false } };
export const dynamic = "force-dynamic";

export default async function OperationsOverviewPage() {
  const result = await fetchOperationsOverview();
  return (
    <OperationsFrame page="overview">
      {result.state === "unavailable" ? (
        <Notice tone="neutral" title="暂时无法读取运行数据" action={<Refresh />} />
      ) : <Overview snapshot={result.snapshot} stale={result.state === "stale"} />}
    </OperationsFrame>
  );
}

function Refresh() {
  return <form action={retryOverview}><SourceRetryButton /></form>;
}

function RecordRow({ label, status, tone, children, link }: {
  label: string;
  status: string;
  tone: Tone;
  children: ReactNode;
  link?: ReactNode;
}) {
  return (
    <tr>
      <th scope="row">{label}</th>
      <td><span className="ops-status" data-tone={tone}>{status}</span></td>
      <td>{children}</td>
      <td>{link}</td>
    </tr>
  );
}

function Overview({ snapshot, stale }: { snapshot: OverviewSnapshot; stale: boolean }) {
  const { asOf, crawl, dailyReport, rag, backup } = snapshot;
  const recent = recentTurn(snapshot);
  const fresh = (stamp: string | null | undefined, hours: number) => {
    if (!stamp) return false;
    const age = Date.parse(asOf) - Date.parse(stamp);
    return age >= 0 && age <= hours * 3_600_000;
  };
  const backupCurrent = fresh(backup?.backupAt, 26);
  const reportCurrent = fresh(dailyReport?.publishedAt, 48);
  const checksum = backup?.checksumStatus ?? "UNVERIFIED";
  const failures = [
    crawl.failed > 0 && "采集",
    recent && rag?.status === "FAILED" && "问答",
    checksum === "FAILED" && "备份校验",
  ].filter(Boolean);
  const hasPoll = fresh(crawl.latestCompletedAt, 1) && crawl.succeeded > 0;
  const complete = hasPoll && dailyReport?.publishedAt && rag && checksum === "PASSED";
  const answerTone = !recent || stale ? "neutral" : rag?.status === "FAILED" ? "danger"
    : rag?.status === "ANSWERED" && !rag.cacheReplay ? "healthy" : "neutral";

  return (
    <>
      {stale ? (
        <Notice tone="warning" title="读取失败，以下为上次快照" asOf={asOf} action={<Refresh />}>
          快照中的记录仅供参考，当前状态待确认。
        </Notice>
      ) : failures.length > 0 ? (
        <Notice tone="danger" title={`优先查看${failures.join("、")}`} asOf={asOf} />
      ) : !complete ? (
        <Notice tone="neutral" title="部分链路缺少记录" asOf={asOf} />
      ) : !recent ? (
        <Notice tone="neutral" title="问答近 72 小时无新样本" asOf={asOf}>
          仅保留上次结果，当前问答可用性待确认。
        </Notice>
      ) : !backupCurrent || !reportCurrent ? (
        <Notice tone="warning" title="部分记录已过期" asOf={asOf} />
      ) : answerTone === "healthy" ? (
        <Notice tone="healthy" title="最近执行记录正常" asOf={asOf} />
      ) : (
        <Notice tone="neutral" title="最近一轮问答未生成新答案" asOf={asOf} />
      )}
      <div className="ops-summary" aria-label={stale ? "上次快照" : "运行摘要"}>
        {[
          ["采集成功率", crawl.succeeded + crawl.failed ? (crawl.succeeded * 100 / (crawl.succeeded + crawl.failed)).toFixed(1) + "%" : "暂无样本", `近 1 小时 · ${crawl.succeeded} 次成功`],
          ["最近日报", dailyReport?.periodKey ?? "暂无记录", reportCurrent ? "48 小时内发布" : "待确认"],
          ["最近问答", rag ? ragStatus[rag.status] : "暂无记录", recent ? "近 72 小时有样本" : "近 72 小时无样本"],
          ["备份校验", backupStatus[checksum], backupCurrent ? "26 小时内备份 · SHA-256" : "备份时间待确认"],
        ].map(([name, value, note]) => <section className="panel" key={name}><span>{name}</span><strong>{value}</strong><small>{note}</small></section>)}
      </div>
      <section aria-labelledby="production-links">
        <h2 id="production-links">最近运行记录</h2>
        <div className="ops-sheet">
          <table className="ops-records" aria-labelledby="production-links">
            <thead>
              <tr><th scope="col">链路</th><th scope="col">状态</th><th scope="col">最近记录</th><th scope="col">详情</th></tr>
            </thead>
            <tbody>
              <RecordRow label="采集" status={stale ? "历史轮询" : crawl.failed ? "轮询有失败" : hasPoll ? "轮询正常" : "无完成记录"}
                tone={stale ? "neutral" : crawl.failed ? "danger" : hasPoll ? "healthy" : "neutral"}
                link={<a href="/admin/operations/sources">查看采集 →</a>}>
                近 1 小时 {crawl.succeeded} 次成功 · {crawl.failed} 次失败
                {crawl.latestCompletedAt && <> · <Clock value={crawl.latestCompletedAt} /></>}
              </RecordRow>
              <RecordRow label="日报" status={dailyReport ? "已发布" : "暂无已发布日报"}
                tone={!stale && reportCurrent ? "healthy" : "neutral"}
                link={dailyReport && <a href={`/reports/daily/${dailyReport.periodKey}`}>查看日报 →</a>}>
                {dailyReport ? <>{dailyReport.periodKey} 期 · {dailyReport.publishedAt
                  ? <Clock value={dailyReport.publishedAt} /> : "发布时间未记录"}
                  {dailyReport.publishedAt && !reportCurrent && " · 超过 48 小时未更新"}</> : "等待发布"}
              </RecordRow>
              <RecordRow label="RAG 问答" tone={answerTone}
                status={recent ? "近 72 小时有完成记录" : "近 72 小时无新样本"}
                link={<a href="/admin/operations/models">查看问答 →</a>}>
                {rag ? <>上次{rag.cacheReplay && rag.status === "ANSWERED" ? "复用历史答案" : ragStatus[rag.status]}
                  {" · "}<Clock value={rag.completedAt} />{rag.model && rag.status === "ANSWERED" &&
                  ` · ${rag.cacheReplay ? "原答案模型 " : ""}${rag.model}`}</> : "暂无完成记录"}
              </RecordRow>
              <RecordRow label="备份 SHA‑256" status={backupStatus[checksum]}
                tone={stale ? "neutral" : checksum === "FAILED" ? "danger" : checksum === "PASSED" && backupCurrent ? "healthy" : "neutral"}>
                {backup?.backupAt ? <Clock value={backup.backupAt} /> : backup ? "暂无备份记录" : "暂无校验记录"}
                {backup?.backupAt && !backupCurrent && " · 超过 26 小时未更新"}
              </RecordRow>
            </tbody>
          </table>
        </div>
      </section>
    </>
  );
}
