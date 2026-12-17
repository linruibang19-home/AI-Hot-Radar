import type { ReactNode } from "react";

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
  return (
    <div className="trace-filter">
      <div role="radiogroup" aria-label="筛选最近问答" className="trace-options">
        {views.map(([key, label]) => (
          <label key={key}>
            <input type="radio" name="trace-view" value={key} defaultChecked={key === "all"}
              data-empty={counts[key] === 0} />
            <span>{label} <b>{counts[key]}</b></span>
          </label>
        ))}
      </div>
      <p role="status">最近记录中没有符合条件的问答。</p>
      {children}
    </div>
  );
}
