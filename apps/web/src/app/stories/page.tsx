import { PageHead } from "@/components/ReadingShell";
import { EventsBoard } from "@/components/Boards";
import { withPublicRead } from "@/lib/read-page";
import { fetchStories } from "@/lib/api";
import type { Metadata } from "next";

export const metadata: Metadata = {
  title: "事件追踪",
  alternates: { canonical: "/stories" },
  description: "把同一事件的多方报道放在一起，优先核验主来源并查看来源时间线。",
};

export const dynamic = "force-dynamic";

async function Page() {
  const stories = await fetchStories(50);
  return <>
    <PageHead title="事件追踪" description="对照多家报道" />
    {stories.length ? <EventsBoard stories={stories} /> : <div className="empty">暂无事件追踪内容。</div>}
  </>;
}

export default withPublicRead(Page);
