import Link from "next/link";
import { feedPath } from "@/lib/reading-links";
import { withPublicRead } from "@/lib/read-page";
import { dayKey, formatPublicationTime, formatToday } from "@/lib/datetime";
import { CategoryTabs, SearchBox } from "@/components/CategoryTabs";
import { HotList } from "@/components/HotList";
import { ItemCard } from "@/components/ItemCard";
import { SortToggle } from "@/components/SortToggle";
import { TimelineDay, TimelineRow } from "@/components/Timeline";
import { fetchCategories, fetchHot, fetchSelected, fetchStats } from "@/lib/api";
import type { SelectedItem, SelectionSort } from "@/lib/api";

// SSR on every request so the first screen is always current (AHR-FEAT-101).
export const dynamic = "force-dynamic";

/** How many day sections start expanded. Older days collapse to stay scannable. */
const OPEN_DAYS = 2;

/**
 * Group entries under a heading appropriate to the active sort.
 *
 * Under "按精选日" the heading is the editorial date the item was picked; under
 * "按发布时间" it is the article's own publication day. Keeping the day heading
 * tied to the sort key avoids a list that looks unsorted because it is grouped
 * by one date and ordered by another.
 */
function groupEntries(
  entries: SelectedItem[],
  sort: SelectionSort,
): Map<string, SelectedItem[]> {
  const groups = new Map<string, SelectedItem[]>();
  for (const entry of entries) {
    const stamp = entry.item.publishedAt ?? entry.item.observedAt;
    const key =
      sort === "latest" ? (dayKey(stamp) ?? "未知日期") : entry.selectedFor;
    const bucket = groups.get(key);
    if (bucket) bucket.push(entry);
    else groups.set(key, [entry]);
  }
  return groups;
}

interface SearchParams {
  category?: string;
  sort?: string;
  q?: string;
}

export async function generateMetadata({ searchParams }: { searchParams: Promise<SearchParams> }) {
  const { category, sort, q } = await searchParams;
  return { alternates: { canonical: "/" }, robots: { index: !(category || sort || q), follow: true } };
}

async function Home({
  searchParams,
}: {
  searchParams: Promise<SearchParams>;
}) {
  const params = await searchParams;
  const category = params.category ?? "all";
  const sort: SelectionSort =
    params.sort === "latest" || params.sort === "heat" ? params.sort : "curated";

  const [selected, stats, hot, categories] = await Promise.all([
    fetchSelected(7, 60, { contentType: category, sort }),
    fetchStats(),
    fetchHot(8),
    fetchCategories(),
  ]);

  const groups = groupEntries(selected, sort);
  const from = feedPath("/", { category: params.category, sort: params.sort });
  const activeLabel = categories.find((tab) => tab.key === category)?.label;

  return (
    <div className="reading-feed selected-feed">
      <header className="page-head">
        <div><h1 className="page-title">精选</h1>
          <p className="page-subtitle">{formatToday()}</p>
        </div>
        <SearchBox action="/items" defaultValue={params.q} category={category} />
      </header>

      <div className="toolbar">
        <CategoryTabs
          tabs={categories}
          active={category}
          basePath="/"
          params={{ sort: params.sort }}
        />
      </div>

      <div className="reading-grid">
        <section aria-label="精选动态" className="reading-stream">
          <SortToggle
            active={sort}
            basePath="/"
            params={{ category: category === "all" ? undefined : category }}
          />

          {selected.length === 0 ? (
            <div className="empty">
              {category === "all" ? (
                "近 7 天暂无精选内容。"
              ) : (
                <>「{activeLabel ?? category}」分类下暂无精选内容，换一个分类看看。</>
              )}
            </div>
          ) : (
            [...groups.entries()].map(([day, entries], index) => (
              <TimelineDay
                key={day}
                day={day}
                count={entries.length}
                defaultOpen={index < OPEN_DAYS}
              >
                {entries.map((entry) => (
                  <TimelineRow
                    key={entry.item.id}
                    time={formatPublicationTime(
                      entry.item.source.id,
                      entry.item.publishedAt,
                      entry.item.observedAt,
                    )}
                  >
                    <ItemCard item={entry.item} from={from} selectionReason={entry.reason} curated />
                  </TimelineRow>
                ))}
              </TimelineDay>
            ))
          )}
        </section>
        <aside className="reading-index" aria-label="延伸阅读">
          <HotList items={hot} />
          <div className="reading-shortcuts">
            <Link href="/reports">AI 日报 <span>按期阅读 →</span></Link>
            <Link href="/stories">事件追踪 <span>对照多家报道 →</span></Link>
          </div>
          <details className="reading-stats">
            <summary>{stats.activeSources.toLocaleString("zh-CN")} 个活跃信源 · {stats.items.toLocaleString("zh-CN")} 条内容</summary>
            <p>已结构化 {stats.enriched.toLocaleString("zh-CN")} 条 · 检索分块 {stats.chunks.toLocaleString("zh-CN")} 个</p>
          </details>
        </aside>
      </div>
    </div>
  );
}

export default withPublicRead(Home);
