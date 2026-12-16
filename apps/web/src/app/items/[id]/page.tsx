import { forMetadata, withPublicRead } from "@/lib/read-page";
import { FollowUpLink } from "@/components/FollowUpLink";
import { feedReturn } from "@/lib/reading-links";
import { publisherUrl, ReadingData, readingMetadata } from "@/lib/reading-meta";
import { formatDateTime } from "@/lib/datetime";

import { BackLink } from "@/components/BackLink";
import { notFound } from "next/navigation";
import { CONTENT_TYPE_LABELS } from "@/components/ItemCard";
import { fetchItem } from "@/lib/api";
import { cache } from "react";

const loadItem = cache(fetchItem);

export const dynamic = "force-dynamic";

export async function generateMetadata({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const item = await forMetadata(loadItem(id));
  return readingMetadata(item?.zhTitle ?? item?.title ?? "动态详情", publisherUrl(item?.canonicalUrl));
}

/** The publisher's host, or nothing. A malformed URL must not 500 the page. */
function hostOf(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return "";
  }
}

async function ItemDetail({
  params,
  searchParams,
}: {
  params: Promise<{ id: string }>;
  searchParams?: Promise<{ from?: string }>;
}) {
  const { id } = await params;
  const back = feedReturn((await searchParams)?.from);
  const item = await loadItem(id);

  if (!item) {
    notFound();
  }

  return (
    <>
      <ReadingData type="Article" title={item.title} url={publisherUrl(item.canonicalUrl)} published={item.publishedAt} />
      <BackLink href={back?.href ?? "/items"}>{back?.label ?? "返回全部动态"}</BackLink>

      <h1 className="page-title">{item.zhTitle ?? item.title}</h1>
      {item.zhTitle && item.zhTitle !== item.title && (
        <p className="page-subtitle">原标题：{item.title}</p>
      )}

      <div className="card-meta" style={{ marginBottom: 18 }}>
        <span>{item.source.name}</span>
        <span>{item.publishedAt ? "发布于" : "收录于"} {formatDateTime(item.publishedAt ?? item.observedAt)}</span>
        {item.source.tier === "primary" && <span className="tag tag-primary">一手来源</span>}
        {item.contentType && (
          <span className="tag">
            {CONTENT_TYPE_LABELS[item.contentType] ?? item.contentType}
          </span>
        )}
        {typeof item.qualityScore === "number" && (
          <span className="tag">质量 {Math.round(item.qualityScore)}</span>
        )}
      </div>

      <div className="detail-body">
        <div className="reading-actions item-actions">
          {/* Evidence always resolves to the publisher, never to our copy
              (AHR-SPEC-000 ADR-009). This is the page's primary action, so it
              reads as one rather than as another neutral outline button. */}
          <a
            className="origin-link"
            href={item.canonicalUrl}
            target="_blank"
            rel="noreferrer noopener"
          >
            阅读原文
            <svg
              className="origin-link-icon"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
              aria-hidden="true"
            >
              <path d="M7 17 17 7" />
              <path d="M9 7h8v8" />
            </svg>
            {hostOf(item.canonicalUrl) && (
              <span className="origin-link-host">{hostOf(item.canonicalUrl)}</span>
            )}
          </a>
          <FollowUpLink title={item.zhTitle ?? item.title} />
        </div>
        {item.summary ? (
          <>
            <h2 className="item-heading">AI 摘要</h2>
            <p style={{ margin: "0 0 18px" }}>{item.summary}</p>
            <p className="summary-disclosure">摘要由 AI 生成，事实请以原文为准。</p>
          </>
        ) : (
          <div className="notice">该条目尚未完成 AI 结构化，以下为正文节选。</div>
        )}

        {item.excerpt && (
          <>
            <h2 className="item-heading">正文节选</h2>
            <p style={{ margin: 0, color: "#43433f" }}>{item.excerpt}</p>
          </>
        )}

        <hr style={{ border: 0, borderTop: "1px solid var(--border)", margin: "22px 0" }} />

        <div className="item-times">
          <div>发布时间：{formatDateTime(item.publishedAt)}</div>
          <div>抓取时间：{formatDateTime(item.observedAt)}</div>
          <div>来源机构：{item.source.organization ?? item.source.name}</div>
        </div>
      </div>
    </>
  );
}

export default withPublicRead(ItemDetail);
