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
  curated = false,
  from,
}: {
  item: ContentItem;
  selectionReason?: string;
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
    <article className="card">
      <header className="card-head">
        <span className="card-source">{item.source.name}</span>
        {!item.publishedAt && <span className="tag">按收录时间</span>}
        {item.source.tier === "primary" && <span className="tag tag-primary">一手来源</span>}
        {curated && <span className="sr-only">精选</span>}
        {item.contentType && (
          <span className="tag">{CONTENT_TYPE_LABELS[item.contentType] ?? item.contentType}</span>
        )}
        {showsHeatBadge(item.hotScore) && (
          <span className="card-heat" title="热度">
            <span className="card-heat-dot" aria-hidden="true" />
            {heatBadge(item.hotScore)}
          </span>
        )}
      </header>

      <h3 className="card-title">
        <Link href={`/items/${item.id}${from ? "?" + new URLSearchParams({ from }) : ""}`}>{title}</Link>
      </h3>

      {body && <p className="card-summary">{body.slice(0, 180)}</p>}

      {/* AHR-PRD-100 §4: the UI must explain why an item was chosen. */}
      {selectionReason && (
        <p className="card-reason"><span className="card-reason-label">推荐理由</span>{selectionReason}</p>
      )}
      <footer className="reading-actions">
        <a href={item.canonicalUrl} target="_blank" rel="noopener noreferrer">阅读原文 ↗</a>
        <FollowUpLink title={title} />
        {others > 0 && <span>另有 {others} 家信源报道</span>}
      </footer>
    </article>
  );
}

export { CONTENT_TYPE_LABELS };
