import type { Metadata } from "next";

export function publisherUrl(value?: string) {
  if (!value) return;
  try {
    const url = new URL(value);
    if (["https:", "http:"].includes(url.protocol) && !url.username && !url.password) return url.href;
  } catch {
    return;
  }
}

export function readingMetadata(title: string, canonical?: string, filtered = false): Metadata {
  return {
    title,
    robots: { index: Boolean(canonical) && !filtered, follow: true },
    alternates: canonical ? { canonical } : undefined,
    openGraph: { type: "website", title, url: canonical, siteName: "AI Hot Radar", locale: "zh_CN" },
    twitter: { card: "summary", title },
  };
}

export function ReadingData({ type, title, url, published }: {
  type: "CollectionPage" | "Article" | "Report";
  title: string;
  url?: string;
  published?: string | null;
}) {
  if (!url) return null;
  const data = {
    "@context": "https://schema.org",
    "@type": type,
    name: title,
    url: new URL(url, process.env.PUBLIC_BASE_URL ?? "http://localhost:3000").href,
    datePublished: published ?? undefined,
  };
  // Titles may contain publisher-provided markup. Keep it inside the JSON string.
  return <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: JSON.stringify(data).replace(/</g, "\\u003c") }} />;
}
