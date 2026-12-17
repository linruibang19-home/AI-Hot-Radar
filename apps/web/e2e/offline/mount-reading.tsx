import { createRoot } from "react-dom/client";
import { Sidebar } from "@/components/Sidebar";
import Home from "@/app/page";
import Items from "@/app/items/page";
import Item from "@/app/items/[id]/page";
import Stories from "@/app/stories/page";
import Story from "@/app/stories/[slug]/page";
import Reports from "@/app/reports/page";
import Models from "@/app/admin/operations/models/page";
import Saved from "@/app/ask/[id]/page";
import Ask from "@/app/ask/page";

// Invoke the real server page functions against local fixtures, without Next or a socket.
const now = "2026-12-17T02:15:00Z";
const date = "2026-12-17";
const stories = [
  ["图像编辑模型开放分层导出，文字与背景可单独修改", "画布研究院", "模型发布", "新版本把图片拆成独立图层，支持单独替换标题、调整配色并导出 SVG。发布说明同时列出了适用的画面类型和导出限制。", "设计团队可以继续编辑生成结果，减少从成图到交付的重复工作。"],
  ["长文档检索评测加入跨页表格和脚注定位", "开放评测组", "研究", "测试集补充中英文混排样本，分别记录答案准确率、段落定位和引用完整性，开放了复现实验用的样例。", "可以把检索遗漏和回答引用错误分开检查。"],
  ["推理框架更新批处理策略，支持按队列负载分配显存", "Atlas Releases", "开源", "维护团队发布调度器更新，加入逐批次统计、内存用量导出和请求取消后的资源回收。迁移指南保留了旧配置兼容方式。", "对比同一批请求的峰值占用有了更直接的依据。"],
  ["语音转写 API 增加说话人时间戳", "声学实验室", "API 更新", "流式结果支持区分多人发言，允许回到录音对应的时间点。", "转写内容更容易回听核对。"],
  ["多语言模型发布端侧推理工具包", "开源社区", "模型发布", "开发者可以离线运行量化示例并导出性能报告。", "为端侧部署提供复现实例。"],
];
const categories = ["model_release", "research", "open_source", "api_update", "model_release"];
const items = stories.map(([title, name, , summary], i) => ({
  id: "document-" + i, title, summary, contentType: categories[i],
  canonicalUrl: "https://original.test/paper/" + i, publishedAt: new Date(Date.parse(now) - i * 1420000).toISOString(),
  observedAt: now, source: { name, id: "source-" + i, tier: i === 4 ? "media" : "primary" },
  independentSources: i === 0 ? 2 : 1, hotScore: 95 - 8 * i,
}));
const slug = "layered-images";
const topic = "分层导出能否替代重新绘制？";
const story = { slug, title: "图像编辑工具开放分层导出", sourceNames: ["画布研究院", "设计观察"],
  independentSources: 2, itemCount: 2, occurredAt: now, heat: 95, contentType: "model_release" };
const timeline = [
  { ...items[0], relationType: "PRIMARY", sourceName: story.sourceNames[0], sourceTier: "primary" },
  { ...items[0], id: "review", relationType: "RELATED", title: topic, sourceName: story.sourceNames[1], sourceTier: "media",
    canonicalUrl: "https://original.test/review", summary: "编辑部试用后发现，重叠文字仍需手动校对，复杂遮挡场景下图层边缘可能残留背景。" },
];
const edition = { date, generatedAt: now, title: "图像编辑走向可交付的分层文件", summary: "今天关注图像分层导出和长文档检索的证据定位。", itemCount: 2, status: "已发布" };
const entries = items.slice(0, 2).map((item, i) => ({ ...item, sourceName: item.source.name, sourceTier: "primary", storySlug: i ? null : slug }));
const report = { ...edition, bodyMarkdown: "", navigation: {}, publishedAt: now,
  stats: { items: 2, sections: 1, sources: 2, primarySources: 2, stories: 1, readingMinutes: 3 },
  sections: [{ key: "today", label: "今日重点", count: 2, items: entries }] };
const thread = "saved";
const origin = "99999999-1111-4abc-bbbb-000000000001";
const question = "图像分层导出有哪些变化？实际使用有什么限制？";
const citations = timeline.map((entry, index) => ({
  number: index + 1, title: entry.title, itemId: entry.id, sourceName: entry.sourceName, sourceTier: entry.sourceTier,
  publishedAt: now, url: entry.canonicalUrl, storySlug: slug, independentSources: 2, supportScore: 0.95, excerpt: entry.summary,
}));
const answer = { queryId: origin, conversationId: thread, question, citations, limitations: ["尚无相同测试条件下的耗时数据，无法确认节省了多少工时。"],
  askedAt: now, refused: false, plan: { time_range: { calendar: { text: date, from: date, to: date, wholeDays: true } } },
  answerMarkdown: [
    "主要变化是**文字、配色和背景可以分开修改**。以前拿到的是一张完整图片，现在可以导出 SVG，继续在设计工具里调整图层 [1]。",
    "### 发布说明确认的能力",
    "- **局部编辑**。修改标题时可以保留其余画面，配色也能单独调整 [1]。\n- **分层交付**。支持将画面导出为 SVG，具体适用范围见发布说明 [1]。",
    "### 实际试用发现的限制",
    "设计观察的编辑部在试用中发现，文字互相重叠时仍需人工校对。前景和背景之间有复杂遮挡时，边缘可能带有残留像素 [2]。",
    "两份材料分别描述了功能范围和样本中的表现。仅凭这一次试用，还无法判断不同画面上的整体成功率 [1] [2]。",
  ].join("\n\n"),
  metrics: { total_ms: 8710, evidence: 8, channels: { dense: 24, sparse: 18 }, stages_ms: { generate: 4320, sparse: 1690 } } };
const traces = [
  ["miss", "answered", 17900, { lookup: 120, retrieval: 7820, dense: 920, sparse: 5290, rerank: 1410, generate: 8760, support: 970 }],
  ["exact", "cached", 98, { lookup: 95 }], ["semantic", "cached", 430, { lookup: 404 }],
  ["refresh", "answered", 12700, { retrieval: 4700, generate: 6200, support: 800 }],
  ["miss", "refused", 2230, { retrieval: 2090, sparse: 1520 }], ["miss", "failed", 32100, { retrieval: 1400 }],
].map(([mode, status, totalMs, stages], i) => ({
  mode, status, totalMs, stages, completedAt: new Date(Date.parse(now) - 170000 * i).toISOString(),
  queryId: i === 5 ? null : origin.slice(0, -1) + (i + 2), originId: status === "cached" ? origin : null, candidates: status === "cached" ? 0 : 45,
}));
const fixtures: Record<string, unknown> = {
  ["/rag/query/" + origin]: answer,
  "/api/v1/stats": { activeSources: 132, items: 18392, enriched: 17920, chunks: 52613 },
  "/api/v1/categories": [{ key: "all", label: "全部", total: 5 }, ...categories.slice(0, 4).map((key, i) => ({ key, label: stories[i][2], total: i ? 1 : 2 }))],
  "/api/v1/hot": items.map((item) => ({ ...item, heat: item.hotScore })),
  "/api/v1/items/document-0": { ...items[0], excerpt: "导出为 SVG 后，可在兼容编辑器中调整标题及各个图层的位置。" },
  "/api/v1/stories": [story], ["/api/v1/stories/" + slug]: { story, timeline },
  "/api/v1/reports": [edition], ["/api/v1/reports/daily/" + date]: report,
  "/api/v1/admin/operations/models": {
    asOf: now, windowDays: 30, primaryModel: "MiniMax-M4", standbyModel: "deepseek-v4-flash", standbyDailyLimit: 10,
    generated: { model: "MiniMax-M4", route: "primary", completedAt: now }, cached: null, traces,
    latency: { samples: 52, minimumSamples: 20, p50Ms: 12700, p95Ms: 32100, sloP95Ms: 30000 },
    cacheCounts: { exact: 29, semantic: 9, miss: 44, refresh: 8, unknown: 1, legacy: 0 },
  },
};
window.fetch = async (url, init) => {
  const { pathname, searchParams } = new URL(String(url), location.href);
  if (init?.method && init.method !== "GET") throw Error("unexpected write");
  const type = searchParams.get("contentType");
  const data = items.filter(item => (!type || item.contentType === type) && item.title.includes(searchParams.get("q") ?? ""));
  if (pathname === "/api/v1/selected") return Response.json(data.map(item => ({ item, selectedFor: date, reason: stories[items.indexOf(item)][4] })));
  if (pathname === "/api/v1/items/days") return Response.json(data.length ? [{ day: date, total: data.length }] : []);
  if (pathname === "/api/v1/items") return Response.json({ data, page: { hasMore: false } });
  if (pathname === "/api/ask" && searchParams.has("starters")) return Response.json({ starters: [] });
  if (pathname === "/api/ask" && searchParams.has("threads")) return Response.json({ threads:
    [question, topic, "哪些检索评测加入了跨页表格？"].map((title, i) => ({ conversationId: i ? "old-" + i : thread, title, turns: 3, lastAskedAt: now })) });
  if (pathname === "/api/ask" && searchParams.has("conversation")) {
    return Response.json({ turns: ["图像编辑有什么新进展？", topic, question].map((q, i) => ({ ...answer, question: q, queryId: origin.slice(0,-1) + (3-i) })) });
  }
  if (!(pathname in fixtures)) throw Error("unexpected read " + pathname);
  return Response.json(fixtures[pathname]);
};

async function renderPage() {
  const path = location.pathname;
  const searchParams = Promise.resolve(Object.fromEntries(new URLSearchParams(location.search)));
  if (path === "/") return Home({ searchParams });
  if (path === "/items") return Items({ searchParams });
  if (path === "/items/document-0") return Item({ params: Promise.resolve({ id: "document-0" }), searchParams });
  if (path === "/reports") return Reports({ searchParams });
  if (path === "/stories") return Stories();
  if (path === "/stories/" + slug) return Story({ params: Promise.resolve({ slug }) });
  if (path === "/admin/operations/models") return Models();
  if (path === "/ask/" + origin) return Saved({ params: Promise.resolve({ id: origin }) });
  if (path === "/ask") {
    sessionStorage.setItem("ahr:conversation", thread);
    return <Ask />;
  }
  throw Error("unexpected offline route " + path);
}
void renderPage().then(page => {
  createRoot(document.getElementById("root")!).render(
    <div className="layout"><Sidebar /><main className="main" id="main"><div className="main-inner">{page}</div></main></div>
  );
});
