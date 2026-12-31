import { PageHead } from "@/components/ReadingShell";
import { TopicsBoard, type TopicSection } from "@/components/Boards";
import { withPublicRead } from "@/lib/read-page";


import { fetchContentTypeMap, fetchTopicMap, fetchVendorMap } from "@/lib/api";


import type { Metadata } from "next";

/**
 * The topic map, in several dimensions rather than one.
 *
 * It used to show only the controlled topic vocabulary, which answers "what is
 * this about" and nothing else. Two questions a reader asks just as often —
 * "what has OpenAI been doing" and "show me only the papers" — were already
 * answerable from data the pipeline had been writing since M2, and neither had
 * a read path: `entity` (677 companies, 832 models) and
 * `content_item.content_type` (11 values, 8.7% null) were both unused here.
 *
 * So this is several sections over several sources, not one vocabulary with
 * company names bolted into it. Bolting them in would have been worse: a topic
 * is what a piece is *about*, a vendor is who it is *about*, and merging them
 * forces "OpenAI's multimodal work" to pick one.
 */

export const metadata: Metadata = {
  title: "主题地图",
  alternates: { canonical: "/topics" },
  description: "AI 主题地图：按公司与模型、技术方向、产业政策与内容形态浏览。",
};

export const dynamic = "force-dynamic";

async function TopicsPage() {
  // Three independent reads rather than one combined endpoint: they have
  // different shapes and different cache keys, and a single payload would make
  // the page wait for the slowest of them.
  const [groups, vendors, contentTypes] = await Promise.all([
    fetchTopicMap(),
    fetchVendorMap(),
    fetchContentTypeMap(),
  ]);

  const sections: TopicSection[] = [
    ...groups.map(group => ({
      name: group.name, cards: group.children.map(c => ({ ...c, href: `/topics/${c.slug}` })),
    })),
    { name: "公司与模型", cards: vendors.map(c => ({ ...c, href: `/vendors/${c.slug}` })) },
    { name: "内容类型", cards: contentTypes.map(c => ({ ...c, href: `/items?category=type%3A${c.slug}` })) },
  ].filter(section => section.cards.length > 0);

  return <>
    <PageHead title="主题地图" description="按方向浏览" />
    {sections.length ? <TopicsBoard sections={sections} /> : <div className="empty">暂无主题数据。</div>}
  </>;
}

export default withPublicRead(TopicsPage);
