export type Tone = "healthy" | "warning" | "danger" | "neutral";

export type ModelProfile = {
  release: string | null;
  generator: string | null;
  generationConfig: string | null;
  prompt: string | null;
  retrieval: string | null;
};

export const profileFields = ["release", "generator", "generationConfig", "prompt", "retrieval"] as const;

export function compareProfiles(current: ModelProfile, evaluated: ModelProfile) {
  return profileFields.map((field) => ({
    field,
    current: current[field],
    evaluated: evaluated[field],
    matches: Boolean(current[field]?.trim()) && current[field] === evaluated[field],
  }));
}

export function releaseVerdict(current: ModelProfile, evaluated: ModelProfile, passed: boolean) {
  const exactMatch = compareProfiles(current, evaluated).every(({ matches }) => matches);
  if (!exactMatch) return { label: "待验收", tone: "neutral" } as const;
  return passed
    ? { label: "验收通过", tone: "healthy" } as const
    : { label: "验收未通过", tone: "danger" } as const;
}

export function modelVerdict(primary: string, backup: string, lastSuccessful: string | null) {
  if (!lastSuccessful) return { label: "暂无成功记录", tone: "neutral" } as const;
  if (lastSuccessful === primary) return { label: "主用出答", tone: "healthy" } as const;
  if (lastSuccessful === backup) return { label: "备用接手", tone: "warning" } as const;
  return { label: "出答模型待确认", tone: "neutral" } as const;
}

export function latencyVerdict(p95Seconds: number | null, samples: number, minimum: number, alertAt: number) {
  if (p95Seconds === null || samples < minimum) {
    return { label: "样本不足", tone: "neutral" } as const;
  }
  return p95Seconds > alertAt
    ? { label: "超出告警阈值", tone: "warning" } as const
    : { label: "在告警阈值内", tone: "healthy" } as const;
}

export type SourceObservation = {
  configured: boolean;
  runtime: "active" | "metadata_only" | "quarantined";
  run: {
    discovered: number;
    attempted: number;
    accepted: number;
    inserted: number | null;
  } | null;
};

export function sourceVerdict({ configured, runtime, run }: SourceObservation) {
  if (!configured) {
    return { label: "已暂停", tone: "neutral", group: "paused" } as const;
  }
  if (runtime === "quarantined") {
    return { label: "已隔离", tone: "danger", group: "attention" } as const;
  }
  if (run && run.attempted > 0 && run.accepted === 0) {
    return { label: "全文未通过", tone: "warning", group: "attention" } as const;
  }
  if (runtime === "metadata_only") {
    return { label: "仅元数据", tone: "warning", group: "attention" } as const;
  }
  if (!run) return { label: "暂无运行记录", tone: "neutral", group: "attention" } as const;
  if (run.discovered === 0) {
    return { label: "无新内容", tone: "healthy", group: "normal" } as const;
  }
  return { label: "采集正常", tone: "healthy", group: "normal" } as const;
}
