"use client";

import { BriefLink } from "./ReadingShell";
import { useSearchParams } from "next/navigation";
import { setReadingFilters } from "./ReadingTools";
import { feedPath } from "@/lib/reading-links";

import { useCallback, useEffect, useRef, useState } from "react";

import { ItemCard } from "@/components/ItemCard";
import { dayHeading } from "@/lib/datetime";
import { ReadError, readJson, record, records } from "@/lib/public-read";
import { appendItems, type ContentItem, type DayBucket, type ItemPage } from "@/lib/api";

/**
 * The full feed, organised by publication date.
 *
 * Three defects led here, and all three came from paginating by item count
 * while the page is read by date:
 *
 * 1. "Load more" was a link to `/items?cursor=…`, which **replaced** the list.
 * 2. A collapsed `<details>` is uncontrolled — React never restores `open`, so
 *    appended items landed in a section that stayed shut.
 * 3. A single day held close to 200 items, so reaching the previous date took
 *    eight clicks that each looked like nothing had happened.
 *
 * Now every date the corpus contains is rendered at once from a cheap GROUP BY,
 * and a day's items are fetched the first time it is opened. There is no
 * "load more" left to misfire: the whole timeline is visible immediately, and
 * nothing is downloaded until a reader asks for it.
 */

const OPEN_BY_DEFAULT = 3;

interface Props {
  days: DayBucket[];
  initialDay?: string;
  initialItems: ContentItem[];
  /**
   * Whether the server-rendered page covered the whole day.
   *
   * The API caps a page at 50 and the busiest day holds far more, so the first
   * paint is often a partial day. Seeding it as `loaded` told the client the
   * day was complete and it never fetched the rest: the header read "89 条"
   * above 50 rows.
   */
  initialComplete?: boolean;
  query?: string;
  category?: string;
}

type DayState = {
  items: ContentItem[];
  loading: boolean;
  failed: false | "timeout" | "unavailable";
  loaded: boolean;
};

export function ItemsFeed({
  days,
  initialDay,
  initialItems,
  initialComplete,
  query,
  category,
}: Props) {
  const params = useSearchParams();
  const dayParam = params.get("day");
  const date = dayParam && days.some(bucket => bucket.day === dayParam) ? dayParam : "";
  const source = params.get("source") || "";
  const [state, setState] = useState<Record<string, DayState>>(() =>
    initialDay
      ? {
          [initialDay]: {
            items: initialItems,
            loading: false,
            failed: false,
            loaded: initialComplete ?? false,
          },
        }
      : {},
  );

  const inFlight = useRef(new Set<string>());
  const loadDay = useCallback(
    async (day: string, retry = false) => {
      // Already loaded, or in flight. Opening and closing a day repeatedly must
      // not re-fetch it.
      if (state[day]?.loaded || state[day]?.loading || inFlight.current.has(day)) return;
      if (state[day]?.failed && !retry) return;
      inFlight.current.add(day);

      setState((current) => ({
        ...current,
        [day]: { items: current[day]?.items ?? [], loading: true, failed: false, loaded: false },
      }));

      try {
        let cursor: string | null = null;
        let collected: ContentItem[] = [];

        // A day is bounded — the busiest so far held 193 items — so it is
        // fetched whole rather than paged in the UI. The API caps a page at 50.
        for (let page = 0; page < 8; page += 1) {
          const params = new URLSearchParams({ day, limit: "50" });
          if (cursor) params.set("cursor", cursor);
          if (query) params.set("q", query);
          if (category && category !== "all") params.set("contentType", category);

          const body = await readJson<ItemPage>(`/api/items?${params}`,
            (value) => record(value) && records(value.data) && record(value.page));

          collected = appendItems(collected, body.data);
          cursor = body.page.nextCursor;
          if (!body.page.hasMore) break;
          if (!cursor || page === 7) throw new ReadError("unavailable");
        }

        setState((current) => ({
          ...current,
          [day]: { items: collected, loading: false, failed: false, loaded: true },
        }));
      } catch (error) {
        setState((current) => ({
          ...current,
          [day]: {
            items: current[day]?.items ?? [], loading: false, loaded: false,
            failed: error instanceof ReadError && error.kind === "timeout" ? "timeout" : "unavailable",
          },
        }));
      } finally {
        inFlight.current.delete(day);
      }
    },
    [state, query, category],
  );

  useEffect(() => {
    if (date) {
      void loadDay(date);
      return;
    }
    for (const bucket of days.slice(0, OPEN_BY_DEFAULT)) void loadDay(bucket.day);
  }, [date, days, loadDay]);

  if (days.length === 0) {
    return <div className="empty">没有匹配的内容。</div>;
  }

  const visible = date ? days.filter(bucket => bucket.day === date) : days;
  const loaded = visible.flatMap(bucket => state[bucket.day]?.items ?? []);
  const sources = new Map(loaded.map(item => [item.source.id, item.source.name]));
  const matches = loaded.filter(item => !source || item.source.id === source);
  const from = feedPath("/items", { q: query, category: category === "all" ? undefined : category, day: date, source });
  return (
    <div className="reading-grid">
      <section className="reading-stream" aria-label="动态列表">
      {visible.map((bucket, index) => {
        const open = Boolean(date) || index < OPEN_BY_DEFAULT;
        const day = state[bucket.day];
        const { date: displayDate, weekday } = dayHeading(bucket.day);

        return (
          <details
            key={date + ":" + bucket.day}
            className="tl-day"
            open={open}
            onToggle={(event) => {
              if (event.currentTarget.open) void loadDay(bucket.day);
            }}
          >
            <summary className="tl-summary">
              <svg
                className="tl-chevron"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2.2"
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              >
                <polyline points="9 6 15 12 9 18" />
              </svg>
              <span className="tl-date">{displayDate}</span>
              <span className="tl-weekday">
                {weekday}
                {weekday && " · "}
                {bucket.total} 条
              </span>
            </summary>

            <div className="tl-body">
              {day?.loading && <p className="filter-note">加载中…</p>}
              {day?.failed && (
                <p className="filter-note" role="alert">
                  {day.failed === "timeout" ? "读取超时。" : "暂时无法读取当天内容。"}
                  <button type="button" className="read-retry" onClick={() => void loadDay(bucket.day, true)}>
                    重新读取
                  </button>
                </p>
              )}
              {source && day?.loaded && !day.items.some(item => item.source.id === source) && <p className="filter-note">当天没有匹配此来源的动态。</p>}
              {day?.items.filter(item => !source || item.source.id === source).map((item) => (
                <div className="tl-row" key={item.id}>
                  <ItemCard showTime item={item} from={from} />
                </div>
              ))}
            </div>
          </details>
        );
      })}
      </section>
      <aside className="reading-index">
        <section className="filter-panel panel">
          <header><h2>筛选动态</h2><button type="button" onClick={() => setReadingFilters({ day: "", source: "" })}>重置</button></header>
          <label>浏览日期<select value={date} onChange={e => setReadingFilters({ day: e.target.value, source: "" })}>
            <option value="">全部日期 · {days.length} 天</option>
            {days.map(b => <option key={b.day} value={b.day}>{b.day} · {b.total} 条</option>)}
          </select></label>
          <label>内容来源 · 已加载范围<select value={source} onChange={e => setReadingFilters({ source: e.target.value })}>
            <option value="">全部来源</option>
            {source && !sources.has(source) && <option value={source}>所选来源在已加载范围内暂无内容</option>}
            {Array.from(sources, ([id, name]) => <option key={id} value={id}>{name}</option>)}
          </select></label>
          <p role="status">已加载 {loaded.length} 条 · 匹配 <strong>{matches.length}</strong> 条</p>
        </section>
        <BriefLink />
      </aside>
    </div>
  );
}
