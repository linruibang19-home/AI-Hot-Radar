"use client";

import { useState, type ReactNode } from "react";

const views = [
  ["all", "全部"],
  ["hit", "缓存命中"],
  ["fresh", "未命中或刷新"],
  ["issue", "失败或拒答"],
] as const;

// Filter server-rendered rows locally. The public client never needs raw traces.
export function TraceFilter({ children, counts }: {
  children: ReactNode;
  counts: Record<typeof views[number][0], number>;
}) {
  const [filter, setFilter] = useState<typeof views[number][0]>("all");
  return (
    <div className="trace-filter" data-filter={filter}>
      <div role="group" aria-label="筛选最近问答" className="trace-options">
        {views.map(([key, label]) => (
          <button key={key} type="button" aria-pressed={key === filter} onClick={() => setFilter(key)}>
            {label} <span>{counts[key]}</span>
          </button>
        ))}
      </div>
      {!counts[filter] && <p role="status">最近记录中没有符合条件的问答。</p>}
      {children}
    </div>
  );
}
