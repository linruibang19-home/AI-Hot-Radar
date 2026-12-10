import type { ReactNode } from "react";

export function Stats({ items }: { items: { label: string; value: ReactNode; note: ReactNode }[] }) {
  return (
    <dl className="ops-stats">
      {items.map(({ label, value, note }) => (
        <div className="ops-stat" key={label}>
          <dt>{label}</dt>
          <dd>{value}</dd>
          <dd className="ops-stat-note">{note}</dd>
        </div>
      ))}
    </dl>
  );
}
