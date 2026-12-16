import { forMetadata, withPublicRead } from "@/lib/read-page";
import { formatDate, formatDateTime } from "@/lib/datetime";
import Link from "next/link";

import { BackLink } from "@/components/BackLink";
import { notFound } from "next/navigation";

import { CONTENT_TYPE_LABELS } from "@/components/ItemCard";
import { fetchStory, formatStorySources } from "@/lib/api";
import { cache } from "react";
import { heatStat } from "@/lib/heat";
import { FollowUpLink } from "@/components/FollowUpLink";
import { ReadingData, readingMetadata } from "@/lib/reading-meta";

import type { Metadata } from "next";

export const dynamic = "force-dynamic";

const loadStory = cache(fetchStory);

function formatStamp(value?: string): string {
  if (!value) return "时间未知";
  return formatDateTime(value);
}

export async function generateMetadata({
  params,
}: {
  params: Promise<{ slug: string }>;
}): Promise<Metadata> {
  const { slug } = await params;
  const detail = await forMetadata(loadStory(slug));
  return readingMetadata(detail?.story.title ?? "事件", `/stories/${encodeURIComponent(detail?.story.slug ?? slug)}`);
}

async function StoryPage({
  params,
}: {
  params: Promise<{ slug: string }>;
}) {
  const { slug } = await params;
  const detail = await loadStory(slug);
  if (!detail) {
    notFound();
  }

  const { story, timeline } = detail;
  const primary = timeline.find((entry) => entry.relationType === "PRIMARY");

  return (
    <>
      <ReadingData type="CollectionPage" title={story.title} url={`/stories/${encodeURIComponent(story.slug ?? slug)}`} />
      <p className="page-subtitle" style={{ marginBottom: 10 }}>
        <BackLink href="/stories">返回事件列表</BackLink>
      </p>

      <header className="page-head">
        <h1 className="page-title">{story.title}</h1>
        <p className="page-subtitle">
          {formatDate(story.occurredAt)} ·{" "}
          {story.itemCount} 篇报道 · {story.independentSources} 家独立信源 · 热度 {heatStat(story.heat)}
          {story.contentType
            ? ` · ${CONTENT_TYPE_LABELS[story.contentType] ?? story.contentType}`
            : ""}
        </p>
        <div className="reading-actions">
          {primary && <a href={primary.canonicalUrl} target="_blank" rel="noreferrer noopener">主来源原文 ↗</a>}
          <FollowUpLink title={story.title} />
        </div>
      </header>

      <section className="story-overview" aria-labelledby="story-overview-heading">
        <p className="story-overview-label" id="story-overview-heading">
          主来源摘要
        </p>
        <p>
          {primary?.summary ??
            "当前主来源还没有可展示的摘要，请直接阅读原文并对照下方其他报道。"}
        </p>
        <p className="story-source-list">
          <span>参与来源</span>
          {formatStorySources(story.sourceNames, 5)}
        </p>
      </section>

      <h2 className="day-heading">来源时间线</h2>

      <div className="tl-body story-timeline">
        {timeline.map((entry) => (
          <div className="tl-row" key={entry.id}>
            <div className="tl-gutter">
              <time className="tl-time">{formatStamp(entry.publishedAt ?? entry.observedAt)}</time>
              <span className="tl-dot" aria-hidden="true" />
            </div>
            <div className="tl-content">
              <article className="card">
                <header className="card-head">
                  <span className="card-source">{entry.sourceName}</span>
                  {!entry.publishedAt && entry.observedAt && <span className="tag">按收录时间</span>}
                  {entry.relationType === "PRIMARY" && (
                    <span className="tag tag-primary">主来源</span>
                  )}
                  {entry.relationType !== "PRIMARY" && (
                    <span className="tag">相关报道</span>
                  )}
                  {entry.sourceTier === "primary" && entry.relationType !== "PRIMARY" && (
                    <span className="tag">一手</span>
                  )}
                </header>

                <h3 className="card-title">
                  <Link href={`/items/${entry.id}`}>{entry.title}</Link>
                </h3>

                {entry.summary && <p className="card-summary">{entry.summary.slice(0, 200)}</p>}

                <p className="reading-actions">
                  <a href={entry.canonicalUrl} target="_blank" rel="noreferrer noopener">
                    阅读原文 ↗
                  </a>
                  <FollowUpLink title={entry.title} />
                </p>
              </article>
            </div>
          </div>
        ))}
      </div>

      <p className="summary-disclosure">事件由算法分组。多家报道可能引用同一份材料，请对照原文核实。</p>
    </>
  );
}

export default withPublicRead(StoryPage);
