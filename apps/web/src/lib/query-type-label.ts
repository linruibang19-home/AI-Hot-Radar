const QUERY_TYPE_LABELS: Record<string, string> = {
  recent_updates: "最新动态",
  timeline: "时间线",
  comparison: "对比",
  fact_check: "事实核查",
  explainer: "原理解释",
  abstention: "开放提问",
};

export function queryTypeLabel(queryType: string): string {
  return QUERY_TYPE_LABELS[queryType] ?? queryType;
}
