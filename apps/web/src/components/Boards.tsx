"use client";

import Link from "next/link";
import { useState } from "react";
import { formatDate } from "@/lib/datetime";
import { formatStorySources, type HotItem, type StorySummary, type MapCard, type VendorMapCard } from "@/lib/api";
import { heatBadge, showsHeatBadge } from "@/lib/heat";
import { Bookmark, useBoardFilter, useTopicLinks } from "./ReadingTools";
import { FollowUpLink } from "./FollowUpLink";
import { BriefLink, SourceMark } from "./ReadingShell";
import { CONTENT_TYPE_LABELS } from "./ItemCard";

function label(kind?: string) {
  return kind ? CONTENT_TYPE_LABELS[kind] ?? kind : "其他";
}

function Switches({ labels, active, onChange }: {
  labels: string[]; active: string; onChange: (value: string) => void;
}) {
  return <div className="radar-bar" role="group" aria-label="筛选">
    {labels.map(name => <button type="button" key={name} aria-pressed={name === active} onClick={() => onChange(name)}>{name}</button>)}
  </div>;
}

export function HeatBoard({ items }: { items: HotItem[] }) {
  const kinds = Array.from(new Set(items.map(i => label(i.contentType))));
  const [filter, setFilter] = useBoardFilter(["全部热点", ...kinds]);
  const peak = Math.max(...items.map(i => i.heat), 1);
  return <>
    <Switches labels={["全部热点", ...kinds]} active={filter} onChange={setFilter} />
    <div className="reading-grid">
      <section className="rank-board panel" aria-label="热门动态">
        <header><span>排名</span><span>热门动态</span><span>相对热度</span><span>热度</span></header>
        {items.map((item, i) => {
          const kind = label(item.contentType);
          if (filter !== "全部热点" && kind !== filter) return null;
          return <Link key={item.id} href={`/items/${item.id}`}>
            <b>{String(i + 1).padStart(2, "0")}</b>
            <div><strong>{item.title}</strong><small>{item.sourceName} · {kind} · {item.independentSources} 家信源</small></div>
            <span className="meter" aria-hidden="true"><i style={{ width: Math.max(0, 100 * item.heat / peak) + "%" }} /></span>
            <strong>{showsHeatBadge(item.heat) ? heatBadge(item.heat) : "—"}</strong>
          </Link>;
        })}
      </section>
      <aside className="reading-index">
        <section className="panel dist">
          <h2>分类分布</h2>
          {kinds.map(k => {
            const count = items.filter(i => label(i.contentType) === k).length;
            return <button type="button" key={k} aria-pressed={filter === k} onClick={() => setFilter(filter === k ? "全部热点" : k)}>
              {k}<span className="meter"><i style={{ width: count / items.length * 100 + "%" }} /></span>{count} 篇
            </button>;
          })}
        </section>
        <section className="panel"><h2>热度说明</h2>
          <p>综合时效、来源权重和独立信源数。筛选后保留总榜排名，条形长度相对于榜首。</p>
          <Link href="/stories">对照多家报道 →</Link>
        </section>
        <BriefLink />
      </aside>
    </div>
  </>;
}

export function EventsBoard({ stories }: { stories: StorySummary[] }) {
  const options = ["全部事件", ...new Set(stories.map(s => label(s.contentType)))];
  const [filter, setFilter] = useBoardFilter(options);
  const [slug, setSlug] = useState("");
  const shown = stories.filter(s => filter === "全部事件" || label(s.contentType) === filter);
  const selected = shown.find(s => s.slug === slug) ?? shown[0];
  return <>
    <Switches labels={options}
      active={filter} onChange={value => { setFilter(value); setSlug(""); }} />
    <div className="reading-grid">
      <section aria-label="事件列表">
        {shown.map(story => <article className="card event-card" key={story.id}>
          <header className="card-head"><span className="tag tag-primary">{label(story.contentType)}</span>
            {formatDate(story.occurredAt)} · {story.itemCount} 篇报道 · {story.independentSources} 家独立信源
            {story.locked && <span className="tag">已锁定</span>}
            {showsHeatBadge(story.heat) && <span className="card-heat">热度 {heatBadge(story.heat)}</span>}
          </header>
          <h2 className="card-title"><Link href={`/stories/${story.slug}`}>{story.title}</Link></h2>
          <p className="event-meta"><SourceMark name={story.primarySourceName || "源"} />
            {story.primarySourceName}{story.primarySourceTier === "primary" && " · 一手来源"}
            <span>参与报道　{formatStorySources(story.sourceNames)}</span></p>
          <footer className="reading-actions">
            <button type="button" aria-pressed={selected?.slug === story.slug} onClick={() => {
              setSlug(story.slug);
              if (window.matchMedia("(max-width: 1199px)").matches) document.getElementById("compare")?.scrollIntoView();
            }}>对照来源</button>
            <FollowUpLink title={story.title} />
            <Link href={`/stories/${story.slug}`}>查看脉络 →</Link>
          </footer>
        </article>)}
      </section>
      {selected && <aside className="reading-index" id="compare" aria-live="polite">
        <section className="panel compare">
          <h2>事件脉络</h2><h3>{selected.title}</h3>
          <ol>{selected.sourceNames.map(name => <li key={name}>{name}</li>)}</ol>
          <Link href={`/stories/${selected.slug}`}>查看报道时间线 →</Link>
        </section>
        <p>来源按发布方统计。不同媒体可能引用同一份材料。</p>
      </aside>}
    </div>
  </>;
}

export type TopicSection = { name: string; cards: ((MapCard | VendorMapCard) & { href: string })[] };
const paths = ["M5 5h14v14H5zM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m14 0h3M2 15h3m14 0h3M9 9h6v6H9z","m7 6-6 6 6 6m10-12 6 6-6 6M14 4l-4 16","m2 8 10-5 10 5-10 5zM2 12l10 5 10-5M2 16l10 5 10-5","M5 20V9m7 11V3m7 17v-7"];
export function TopicsBoard({ sections }: { sections: TopicSection[] }) {
  const options = ["全部主题", ...sections.map(g => g.name), "已关注"];
  const [filter, setFilter] = useBoardFilter(options);
  const followed = useTopicLinks();
  const visible = sections.flatMap(group => group.cards.map(card => ({ ...card, group: group.name })))
    .filter(card => filter === "全部主题" || filter === card.group || (filter === "已关注" && followed.some(t => t.href === card.href)));
  return <>
    <Switches labels={options} active={filter} onChange={setFilter} />
    {!visible.length && <p className="empty">这里还没有主题。点击主题旁的加号即可关注。</p>}
    <div className="map-grid">
      {visible.map((card, index) => <article key={card.href} className="panel map-tile">
        <header>
          <span className="map-glyph" data-tone={index % 5}><svg width="23" height="23" viewBox="0 0 24 24" stroke="currentColor" strokeWidth="1.6" fill="none" aria-hidden="true"><path d={paths[index % paths.length]} /></svg></span>
          <div><h2><Link href={card.href}>{card.name}</Link></h2><small>{card.group}</small></div>
          <Bookmark topic title={card.name} href={card.href} />
        </header>
        {card.description && <p>{card.description}</p>}
        {"recentPrimaryTotal" in card && <small>近 7 天 {card.recentPrimaryTotal} 条核心动态 · {card.relatedTotal} 相关 · {card.mentionTotal} 提及</small>}
        <Link href={card.href}>查看 {card.total} 条{"recentPrimaryTotal" in card ? "核心动态" : "内容"} →</Link>
      </article>)}
    </div>
  </>;
}
