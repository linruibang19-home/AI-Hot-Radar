"use client";

export function RetryRead() {
  return (
    <button className="read-retry" type="button" onClick={() => window.location.reload()}>
      重新读取
    </button>
  );
}

export function ReadFailure({ timeout = false }: { timeout?: boolean }) {
  return (
    <section className="empty" role="alert">
      <h1>{timeout ? "读取超时" : "暂时无法读取内容"}</h1>
      <p>请稍后重试，当前地址和筛选条件会保留。</p>
      <RetryRead />
    </section>
  );
}
