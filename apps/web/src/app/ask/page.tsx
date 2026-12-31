import { PageHead } from "@/components/ReadingShell";
import { AskPanel } from "@/components/AskPanel";

import type { Metadata } from "next";

export const metadata: Metadata = {
  title: "RAG 问答",
  robots: { index: false, follow: false },
  description: "基于站内已采集资讯的问答，每条事实都标注来源，证据不足时明确拒答。",
};

export const dynamic = "force-dynamic";

export default function AskPage() {
  return (
    <>
      <PageHead title="RAG 问答" description="来源可查，证据不足会拒答。" />

      <AskPanel />
    </>
  );
}
