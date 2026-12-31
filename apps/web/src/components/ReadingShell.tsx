import Link from "next/link";
import type { ReactNode } from "react";
import { SearchBox } from "./CategoryTabs";

export function PageHead({ title, description, category, query, id, readOnly }: {
  title: string; description: ReactNode; category?: string; query?: string; id?: string; readOnly?: boolean;
}) {
  return (
    <header className="radar-head">
      <div><h1 id={id}>{title}</h1><p>{description}</p></div>
      {readOnly ? <Link className="searchbox" href="/items#content-search">搜索站内资讯 →</Link>
        : <SearchBox action="/items" category={category} defaultValue={query} />}
    </header>
  );
}

export function BriefLink() {
  return (
    <Link className="brief-panel" href="/reports">
      <span>AI 简报</span>
      <strong>模型与开源进展，一份简报读完</strong>
      <span>阅读最新一期 →</span>
    </Link>
  );
}

export function SourceMark({ name }: { name: string }) {
  return <span className="source-mark" data-tone={name.charCodeAt(0) % 5} aria-hidden="true">{name.slice(0, 1).toUpperCase()}</span>;
}
