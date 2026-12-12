"use client";

import { useFormStatus } from "react-dom";

export function SourceRetryButton() {
  const { pending } = useFormStatus();
  return (
    <button type="submit" className="ops-source-retry" disabled={pending}>
      {pending ? "正在重试…" : "重试"}
    </button>
  );
}
