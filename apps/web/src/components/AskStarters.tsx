import { useEffect, useState } from "react";

import { starterResponse, type Starter } from "@/lib/ask-starters";
import { readJson } from "@/lib/public-read";

export function RadarMark() {
  return (
    <svg viewBox="0 0 460 180" className="starter-radar" aria-hidden="true" fill="none">
      <defs>
        <radialGradient id="radar-glow"><stop stopColor="#a7efd6" stopOpacity=".5" /><stop offset="1" stopColor="#a7efd6" stopOpacity="0" /></radialGradient>
        <linearGradient id="radar-sector" x1="0" y1="1" x2="1" y2="0"><stop stopColor="#1aa58b" stopOpacity=".5"/><stop offset="1" stopColor="#1aa58b" stopOpacity="0"/></linearGradient>
      </defs>
      <g transform="translate(270 160)">
        <circle r="173" fill="url(#radar-glow)" />
        <g stroke="#49bfa4" opacity=".32">
          {[34, 65, 96, 127, 158, 189].map((r,i) => <circle key={r} r={r} opacity={1 - i/7} strokeDasharray={i%2 ? "3 5" : undefined} />)}
          <path d="M-248 0H184 M0-155V26 M-157-157L20 20 M-20 20L157-157" strokeDasharray="3 5" />
        </g>
        <path d="M0 0L51-116A127 127 0 0 1 115-54Z" fill="url(#radar-sector)"/>
        <path d="M0 0L115-54" stroke="#109a82" strokeWidth="1.5"/>
        {[[0,0,6],[86,-40,5],[-15,-64,3],[-81,-51,4],[-34,10,3],[72,-103,4],[-152,-37,3],[151,-46,3]].map(([x,y,r]) =>
          <g key={x}><circle cx={x} cy={y} r={r+5} fill="#16a98d" opacity=".1"/><circle cx={x} cy={y} r={r} fill="#13a58a" stroke="white" strokeWidth="1.5"/></g>)}
      </g>
    </svg>
  );
}

const marks = [
  "M13 2 3 14h8l-1 8 11-13h-9z",
  "M7 7l-5 5 5 5M17 7l5 5-5 5M14 4l-4 16",
  "m12 2 10 6-10 6L2 8z M2 12l10 6 10-6 M2 16l10 6 10-6",
  "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M16 12a4 4 0 1 1-8 0 4 4 0 1 1 8 0",
];

export function AskStarters({ range, onPick, disabled }: {
  range?: { from: string; to: string };
  onPick: (question: string) => void;
  disabled: boolean;
}) {
  const query = range ? "&timeFrom=" + range.from + "&timeTo=" + range.to : "";
  const [items, setItems] = useState<Starter[] | "error" | null>(null);
  const [retry, setRetry] = useState(0);
  const [offset, setOffset] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    readJson<{ starters: Starter[] }>("/api/ask?starters=1" + query, starterResponse, false, controller.signal)
      .then(({ starters }) => { if (!controller.signal.aborted) setItems(starters); })
      .catch(() => { if (!controller.signal.aborted) setItems("error"); });
    return () => controller.abort();
  }, [query, retry]);

  return (
    <>
      <div className="starter-head">
        <h3><svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true"><path d="m10 3 2.4 7.6L20 13l-7.6 2.4L10 23l-2.4-7.6L0 13l7.6-2.4ZM19 1v7m-3.5-3.5h7"/></svg>推荐提问</h3>
        <span>{range ? "所选日期" : "近 7 天"} · 来自站内原文</span>
        {Array.isArray(items) && items.length > 4 && (
          <button type="button" onClick={() => setOffset((offset + 4) % items.length)}>
            <span aria-hidden="true">↻</span> 换一批
          </button>
        )}
      </div>
      {items === null ? <p>正在读取最新原文…</p> :
        items === "error" ? (
          <p>暂时无法读取推荐，你可以直接提问。 <button type="button" onClick={() => {
            setItems(null);
            setRetry(n => n + 1);
          }}>重新读取</button></p>
        ) : !items.length ? <p>这段时间暂无可推荐的原文。可以更换日期，或直接输入问题。</p> :
        <div className="starter-grid" aria-live="polite">
          {Array.from({ length: Math.min(items.length, 4) }, (_, i) => {
            const item = items[(i + offset) % items.length];
            return (
              <button className="ask-example" key={item.question} type="button" disabled={disabled}
                title={item.question} onClick={() => onPick(item.question)}>
                <span className="starter-meta">
                  <svg width="32" height="32" viewBox="0 0 24 24" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round" fill="none" aria-hidden="true"><path d={marks[i]} /></svg>
                  <b>{item.category}</b><span>{item.source}</span>
                  <time dateTime={item.publishedOn}>{item.publishedOn.slice(5).replace("-", ".")}</time>
                  <span aria-hidden="true">↗</span>
                </span>
                <span className="starter-question">{item.question}</span>
              </button>
            );
          })}
        </div>}
    </>
  );
}
