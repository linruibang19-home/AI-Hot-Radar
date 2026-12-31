import { PageHead } from "@/components/ReadingShell";
import Link from "next/link";
import type { ReactNode } from "react";
import { formatShortDateTime } from "@/lib/datetime";
import type { Tone } from "./status";
import "./status-view.css";

const mainLinks = [
  ["overview", "概览", "/admin/operations"],
  ["sources", "采集", "/admin/operations/sources"],
  ["models", "问答", "/admin/operations/models"],
] as const;

const qaLinks = [
  ["models", "运行", "/admin/operations/models"],
  ["quality", "质量验收", "/admin/operations/quality"],
] as const;

type Page = (typeof mainLinks | typeof qaLinks)[number][0];

export function OperationsFrame({ page, children }: { page: Page; children: ReactNode }) {
  const inQA = page === "models" || page === "quality";
  return (
    <section className="ops-view" aria-labelledby="operations-page-title">
      <PageHead readOnly title="运维状态" description="只读概览" id="operations-page-title" />
      <nav className="ops-tabs radar-bar" aria-label="运维状态">
        {mainLinks.map(([key, label, href]) => (
          <Link key={key} href={href} prefetch={false}
            aria-current={key === "models" && inQA ? "true" : page === key ? "page" : undefined}>
            {label}
          </Link>
        ))}
      </nav>
      {inQA && (
        <nav className="ops-switch" aria-label="问答视图">
          {qaLinks.map(([key, label, href]) => (
            <Link key={key} href={href} prefetch={false} aria-current={page === key ? "page" : undefined}>
              {label}
            </Link>
          ))}
        </nav>
      )}
      {children}
    </section>
  );
}

export function Clock({ value }: { value: string }) {
  return <time dateTime={value}>{formatShortDateTime(value)}</time>;
}

const marks = { healthy: "✓", warning: "!", danger: "!", neutral: "i" };

export function Notice({ tone, title, asOf, children, action }: {
  tone: Tone;
  title: string;
  asOf?: string;
  children?: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className="ops-notice" data-tone={tone} role="status">
      <span aria-hidden="true">{marks[tone]}</span>
      <div>
        <h2>{title}</h2>
        {children && <p>{children}</p>}
      </div>
      {asOf && <small>数据读取于 <Clock value={asOf} /></small>}
      {action}
    </div>
  );
}
