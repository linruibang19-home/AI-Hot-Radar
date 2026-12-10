import type { ReactNode } from "react";
import { browserAccessConfig, operationsPath, sessionPath } from "./session";
import "./workbench.css";

const pages = {
  overview: { label: "生产概览", path: operationsPath },
  quality: { label: "问答验收", path: `${operationsPath}/quality` },
  models: { label: "模型运行", path: `${operationsPath}/models` },
  sources: { label: "信源健康", path: `${operationsPath}/sources` },
} as const;

export function OperationsFrame({
  page, forbidden, loginFailed, children,
}: {
  page: keyof typeof pages;
  forbidden: boolean;
  loginFailed?: boolean;
  children: ReactNode;
}) {
  const canLogin = browserAccessConfig() !== null;
  return (
    <section className="ops-surface ops-main ops-live" aria-labelledby="operations-page-title">
      {forbidden ? (
        <>
          <header className="ops-header"><h1 id="operations-page-title">运维工作台</h1></header>
          <section className="ops-panel ops-access">
            <h2>需要运维只读权限</h2>
            {canLogin ? (
              <form action={sessionPath} method="post">
                <input type="hidden" name="intent" value="login" />
                <label htmlFor="ops-access-key">运维访问密钥</label>
                <input id="ops-access-key" type="password" name="accessKey" required maxLength={64}
                  autoComplete="current-password" aria-describedby={loginFailed ? "ops-login-error" : undefined} />
                {loginFailed && <p id="ops-login-error" role="alert">无法登录，请核对访问密钥。</p>}
                <button className="ops-access-submit" type="submit">进入工作台</button>
              </form>
            ) : <p>浏览器运维入口尚未启用。</p>}
          </section>
        </>
      ) : (
        <>
          <div className="ops-live-toolbar">
            <nav className="ops-filters" aria-label="运维工作台">
              {Object.entries(pages).map(([key, item]) => (
                <a key={item.path} href={item.path} aria-current={key === page ? "page" : undefined}>{item.label}</a>
              ))}
            </nav>
            {canLogin && (
              <form action={sessionPath} method="post">
                <input type="hidden" name="intent" value="logout" />
                <button className="ops-signout" type="submit">退出</button>
              </form>
            )}
          </div>
          {children}
        </>
      )}
    </section>
  );
}
