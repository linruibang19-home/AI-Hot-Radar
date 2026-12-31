import { dayKey, formatPublicationTime } from "@/lib/datetime";
import { Bookmark } from "./ReadingTools";
import { SourceMark } from "./ReadingShell";
import Link from "next/link";
import { FollowUpLink } from "./FollowUpLink";

import type { ContentItem } from "@/lib/api";
import { toPlainPreview } from "@/lib/content-preview";
import { heatBadge, showsHeatBadge } from "@/lib/heat";

const CONTENT_TYPE_LABELS: Record<string, string> = {
  model_release: "模型发布",
  product_release: "产品发布",
  api_update: "API 更新",
  research: "研究",
  open_source: "开源",
  business: "商业",
  policy: "政策",
  security: "安全",
  opinion: "观点",
  tutorial: "教程",
};

export function ItemCard({
  item,
  selectionReason,
  lead,
  showTime = false,
  curated = false,
  from,
}: {
  item: ContentItem;
  selectionReason?: string;
  lead?: boolean;
  showTime?: boolean;
  curated?: boolean;
  from?: string;
}) {
  // Public list queries already require reader-ready enrichment. Keep this
  // presentation boundary as defence in depth: detail/vendor callers may still
  // carry third-party HTML or Markdown in their original excerpt.
  const title = toPlainPreview(item.zhTitle ?? item.title) || "未命名动态";
  const body = toPlainPreview(item.summary ?? item.excerpt);
  const others = (item.independentSources ?? 1) - 1;

  return (
    <article className={lead ? "card radar-lead" : "card"}>
      <header className="card-head">
        {lead ? <strong className="lead-label">✧ 精选重点</strong> : <SourceMark name={item.source.name} />}
        <span className="card-source">{item.source.name}</span>
        {(showTime || lead) && <time dateTime={item.publishedAt ?? item.observedAt}>
          {lead && (dayKey(item.publishedAt ?? item.observedAt) ?? "日期待确认") + " · "}
          {formatPublicationTime(item.source.id, item.publishedAt, item.observedAt)}
        </time>}
        {!item.publishedAt && <span className="tag">按收录时间</span>}
        {item.source.tier === "primary" && <span className="tag tag-primary">一手来源</span>}
        {curated && <span className="sr-only">精选</span>}
        {item.contentType && (
          <span className="tag">{CONTENT_TYPE_LABELS[item.contentType] ?? item.contentType}</span>
        )}
        {showsHeatBadge(item.hotScore) && (
          <span className="card-heat" title="热度">
            <span className="heat-label">热度 </span>
            {heatBadge(item.hotScore)}
          </span>
        )}
      </header>

      <h3 className="card-title">
        <Link href={`/items/${item.id}${from ? "?" + new URLSearchParams({ from }) : ""}`}>{title}</Link>
      </h3>

      {body && <p className="card-summary">{body.length > (lead ? 82 : 150) ? body.slice(0, lead ? 82 : 150) + "…" : body}</p>}

      {/* AHR-PRD-100 §4: the UI must explain why an item was chosen. */}
      {selectionReason && (
        <details className="card-reason"><summary><span className="card-reason-label">值得关注</span><span>{selectionReason}</span></summary></details>
      )}
      <footer className="reading-actions">
        {lead && <Link className="lead-action" href={`/items/${item.id}${from ? "?" + new URLSearchParams({ from }) : ""}`}>阅读详情 →</Link>}
        <a href={item.canonicalUrl} target="_blank" rel="noopener noreferrer">阅读原文 ↗</a>
        <FollowUpLink title={title} />
        {others > 0 && <span>另有 {others} 家信源报道</span>}
        <Bookmark title={title} href={`/items/${item.id}`} />
      </footer>
    </article>
  );
}

export { CONTENT_TYPE_LABELS };
