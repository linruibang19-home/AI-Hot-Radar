import { withPublicRead } from "@/lib/read-page";
import { notFound } from "next/navigation";
import { readingMetadata } from "@/lib/reading-meta";

import { ReportWorkspace } from "@/components/ReportWorkspace";
import { fetchReport, fetchReports, normalisePeriod } from "@/lib/api";

export const dynamic = "force-dynamic";

export async function generateMetadata({ params }: { params: Promise<{ period: string; key: string }> }) {
  const { period, key } = await params;
  return readingMetadata(`AI 简报 · ${key}`, `/reports/${encodeURIComponent(period)}/${encodeURIComponent(key)}`);
}

async function ReportPage({
  params,
}: {
  params: Promise<{ period: string; key: string }>;
}) {
  const raw = await params;
  const period = normalisePeriod(raw.period);

  // Do not silently turn an invalid URL into a daily report.
  if (raw.period !== period) {
    notFound();
  }

  const [reports, report] = await Promise.all([
    fetchReports(60, period),
    fetchReport(period, raw.key),
  ]);

  if (!report) {
    notFound();
  }

  return <ReportWorkspace period={period} reports={reports} report={report} />;
}

export default withPublicRead(ReportPage);
