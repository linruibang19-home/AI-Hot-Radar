import { AskPanel } from "@/components/AskPanel";

import type { Metadata } from "next";

export const metadata: Metadata = {
  title: "RAG 问答",
  description: "基于站内已采集资讯的问答，每条事实都标注来源，证据不足时明确拒答。",
};

export const dynamic = "force-dynamic";

export default function AskPage() {
  return (
    <>
      <header className="page-head">
        <h1 className="page-title">RAG 问答</h1>
        <p className="page-subtitle">基于站内原文回答，来源可查，证据不足会拒答。</p>
      </header>

      <AskPanel />
    </>
  );
}
