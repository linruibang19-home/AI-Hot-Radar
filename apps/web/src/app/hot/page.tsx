import { PageHead } from "@/components/ReadingShell";
import { HeatBoard } from "@/components/Boards";
import { withPublicRead } from "@/lib/read-page";
import { fetchHot } from "@/lib/api";
import type { Metadata } from "next";

export const metadata: Metadata = {
  title: "热点榜",
  alternates: { canonical: "/hot" },
  description: "按时效、来源权重与独立信源数排序的 AI 热点榜。",
};

export const dynamic = "force-dynamic";

async function Page() {
  const items = await fetchHot(30);
  return <>
    <PageHead title="热点榜" description="按热度排序" />
    {items.length ? <HeatBoard items={items} /> : <div className="empty">暂时没有上榜内容。</div>}
  </>;
}

export default withPublicRead(Page);
