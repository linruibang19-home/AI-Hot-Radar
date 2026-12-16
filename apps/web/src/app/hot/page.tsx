import { withPublicRead } from "@/lib/read-page";
import Link from "next/link";

import { HotList } from "@/components/HotList";
import { fetchHot } from "@/lib/api";

import type { Metadata } from "next";

export const metadata: Metadata = {
  title: "热点榜",
  alternates: { canonical: "/hot" },
  description: "按时效、来源权重与独立信源数排序的 AI 热点榜。",
};

export const dynamic = "force-dynamic";

async function HotPage() {
  const items = await fetchHot(30);

  return (
    <>
      <header className="page-head">
        <h1 className="page-title">热点榜</h1>
        {/* 原文是完整的热度公式加一段它与质量分的辨析。那属于文档，见
            docs/spec；副标题只需要让人知道这一页按什么排。 */}
        <p className="page-subtitle">越新、越多信源报道的越靠前，热度随时间衰减</p>
      </header>

      {items.length === 0 ? (
        <div className="empty">
          暂时没有上榜内容。
        </div>
      ) : (
        <HotList items={items} limit={30} showMore={false} />
      )}

      <p className="summary-disclosure">
        独立信源数来自事件聚类。可前往 <Link href="/stories">事件追踪</Link> 对照多家报道。
      </p>
    </>
  );
}

export default withPublicRead(HotPage);
