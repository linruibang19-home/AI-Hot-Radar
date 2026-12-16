import { forMetadata, withPublicRead } from "@/lib/read-page";
import { notFound } from "next/navigation";

import { AskPanel } from "@/components/AskPanel";
import { BackLink } from "@/components/BackLink";
import { loadSavedAnswer as load } from "@/lib/saved-answer";

import type { Metadata } from "next";

/**
 * A single answer at its own address.
 *
 * Every answer has been written to `rag_query` since the feature shipped, and
 * the id was already returned to the browser — but with no route reading it
 * back, that id pointed at nothing. An answer could be produced, read once, and
 * then only be found again by scrolling the shared history list.
 *
 * Rendered on the server so a shared link carries the question in its title and
 * the answer in its HTML, rather than being an empty shell that fills in after
 * a fetch.
 */

export const dynamic = "force-dynamic";

export async function generateMetadata({
  params,
}: {
  params: Promise<{ id: string }>;
}): Promise<Metadata> {
  const { id } = await params;
  const conversation = await forMetadata(load(id));
  if (!conversation) return { title: "RAG 问答记录", robots: { index: false, follow: false } };

  return {
    robots: { index: false, follow: false },
    title: conversation.question ?? "RAG 问答记录",
    description: conversation.refused
      ? "证据不足，本站拒绝回答这个问题。"
      : conversation.answerMarkdown.replace(/[[\]*#]/g, "").slice(0, 140),
  };
}

async function AskPermalinkPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const conversation = await load(id);
  if (!conversation) notFound();

  return (
    <>
      <header className="page-head">
        <BackLink href="/ask">返回 RAG 问答</BackLink>
        <h1 className="page-title">RAG 问答记录</h1>
        <p className="page-subtitle">这是提问时保存的回答。对话和追问对所有访客公开，请勿输入隐私信息。</p>
      </header>

      {/* The same panel, seeded. Re-rendering the answer here with a second
          copy of the citation renderer would let the two drift — and the one
          that drifted would be the shared link, which is the copy other people
          see. The retrieval trace rides along inside `initial` and renders
          under the answer; only the permalink fetches it, because it is forty
          rows per question and the list page shows twenty questions. */}
      <AskPanel initial={conversation} />
    </>
  );
}

export default withPublicRead(AskPermalinkPage);
