import type { ReactNode } from "react";
import "./workbench.css";

const operationsPath = "/admin/operations";

const pages = {
  overview: { label: "生产概览", path: operationsPath },
  quality: { label: "问答验收", path: `${operationsPath}/quality` },
  models: { label: "模型运行", path: `${operationsPath}/models` },
  sources: { label: "信源健康", path: `${operationsPath}/sources` },
} as const;

export function OperationsFrame({ page, children }: {
  page: keyof typeof pages;
  children: ReactNode;
}) {
  return (
    <section className="ops-surface ops-main ops-live" aria-labelledby="operations-page-title">
      <nav className="ops-filters ops-live-toolbar" aria-label="运维工作台">
        {Object.entries(pages).map(([key, item]) => (
          <a key={item.path} href={item.path} aria-current={key === page ? "page" : undefined}>{item.label}</a>
        ))}
      </nav>
      {children}
    </section>
  );
}
