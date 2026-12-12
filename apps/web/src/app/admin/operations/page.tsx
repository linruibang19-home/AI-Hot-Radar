import type { Metadata } from "next";
import type { ReactNode } from "react";
import { Clock, Notice, OperationsFrame } from "@/features/operations/OperationsFrame";
import { backupStatus, fetchOperationsOverview, ragStatus } from "@/features/operations/overview-api";
import type { OverviewSnapshot } from "@/features/operations/overview-api";
import type { Tone } from "@/features/operations/status";

export const metadata: Metadata = { title: "运维状态 · 概览", robots: { index: false, follow: false } };
export const dynamic = "force-dynamic";

export default async function OperationsOverviewPage() {
  const result = await fetchOperationsOverview();
  return (
    <OperationsFrame page="overview">
      {result.state === "ready"
        ? <Overview snapshot={result.snapshot} />
        : <Notice tone="neutral" title="暂时无法读取运行数据" />}
    </OperationsFrame>
  );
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

function Overview({ snapshot }: { snapshot: OverviewSnapshot }) {
  const { asOf, crawl, dailyReport, rag, backup } = snapshot;
  const checksum = backup?.checksumStatus ?? "UNVERIFIED";
  const failures = [
    crawl.failed > 0 && "采集",
    rag?.status === "FAILED" && "问答",
    checksum === "FAILED" && "备份校验",
  ].filter(Boolean);
  const hasPoll = !!crawl.latestCompletedAt && crawl.succeeded > 0;
  const complete = hasPoll && dailyReport?.publishedAt && rag && checksum === "PASSED";
  const answerTone = rag?.status === "FAILED" ? "danger"
    : rag?.status === "ANSWERED" && !rag.cacheReplay ? "healthy" : "neutral";

  return (
    <>
      {failures.length > 0 ? (
        <Notice tone="danger" title={`优先查看${failures.join("、")}`} asOf={asOf} />
      ) : !complete ? (
        <Notice tone="neutral" title="部分链路缺少记录" asOf={asOf} />
      ) : answerTone === "healthy" ? (
        <Notice tone="healthy" title="最近执行记录正常" asOf={asOf} />
      ) : (
        <Notice tone="neutral" title="最近一轮问答未生成新答案" asOf={asOf} />
      )}
      <section aria-labelledby="production-links">
        <h2 id="production-links">最近运行记录</h2>
        <div className="ops-sheet">
          <table className="ops-records" aria-labelledby="production-links">
            <thead>
              <tr><th scope="col">链路</th><th scope="col">状态</th><th scope="col">最近记录</th><th scope="col">详情</th></tr>
            </thead>
            <tbody>
              <RecordRow label="采集" status={crawl.failed ? "轮询有失败" : hasPoll ? "轮询正常" : "无完成记录"}
                tone={crawl.failed ? "danger" : hasPoll ? "healthy" : "neutral"}
                link={<a href="/admin/operations/sources">查看采集 →</a>}>
                近 1 小时 {crawl.succeeded} 次成功 · {crawl.failed} 次失败
                {crawl.latestCompletedAt && <> · <Clock value={crawl.latestCompletedAt} /></>}
              </RecordRow>
              <RecordRow label="日报" status={dailyReport ? "已发布" : "暂无已发布日报"}
                tone={dailyReport ? "healthy" : "neutral"}
                link={dailyReport && <a href={`/reports/daily/${dailyReport.periodKey}`}>查看日报 →</a>}>
                {dailyReport ? <>{dailyReport.periodKey} 期 · {dailyReport.publishedAt
                  ? <Clock value={dailyReport.publishedAt} /> : "发布时间未记录"}</> : "等待发布"}
              </RecordRow>
              <RecordRow label="问答" tone={answerTone}
                status={!rag ? "暂无完成记录" : rag.cacheReplay && rag.status === "ANSWERED" ? "复用历史答案" : ragStatus[rag.status]}
                link={<a href="/admin/operations/models">查看问答 →</a>}>
                {rag ? <><Clock value={rag.completedAt} />{rag.model && rag.status === "ANSWERED" &&
                  ` · ${rag.cacheReplay ? "原答案模型 " : ""}${rag.model}`}</> : "等待首轮问答"}
              </RecordRow>
              <RecordRow label="备份 SHA‑256" status={backupStatus[checksum]}
                tone={checksum === "PASSED" ? "healthy" : checksum === "FAILED" ? "danger" : "neutral"}>
                {backup?.backupAt ? <Clock value={backup.backupAt} /> : backup ? "暂无备份记录" : "暂无校验记录"}
              </RecordRow>
            </tbody>
          </table>
        </div>
      </section>
    </>
  );
}
