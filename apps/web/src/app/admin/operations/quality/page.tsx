import type { Metadata } from "next";
import { Notice, OperationsFrame } from "@/features/operations/OperationsFrame";
import evaluation from "@/data/eval-summary.json";
import { fetchRagProfile } from "@/features/operations/rag-profile-api";
import { compareProfiles, releaseVerdict } from "@/features/operations/status";
import type { ModelProfile } from "@/features/operations/status";
import { historicalReleasePassed } from "@/lib/rag-release";
import { RetryRead } from "@/components/ReadFailure";

export const metadata: Metadata = { title: "运维状态 · 质量验收", robots: { index: false, follow: false } };
export const dynamic = "force-dynamic";

const fieldLabels = {
  release: "AI Service 发布版本",
  generator: "主用生成模型",
  generationConfig: "生成配置指纹",
  prompt: "问答提示词版本",
  retrieval: "检索配置指纹",
} satisfies Record<keyof ModelProfile, string>;

const release = evaluation.release;
const percent = new Intl.NumberFormat("zh-CN", { style: "percent", minimumFractionDigits: 1 });

function ProfileComparison({ current }: { current: ModelProfile }) {
  const verdict = releaseVerdict(current, release.profile, historicalReleasePassed);
  const checks = compareProfiles(current, release.profile);
  const matched = checks.filter((row) => row.matches).length;
  const differences = checks.filter((row) => !row.matches && row.current && row.evaluated);
  const missing = checks.length - matched - differences.length;
  const reasons = [
    differences.length > 0 && `${differences.map((row) => fieldLabels[row.field]).join("、")}与评测记录不同`,
    missing > 0 && `${missing} 项配置缺少核对记录`,
  ].filter(Boolean);

  return (
    <>
      <Notice tone={verdict.tone} title={`当前配置${verdict.label}`}>
        {reasons.length > 0
          ? `${reasons.join("，")}。历史成绩仅供参考。`
          : "当前配置与冻结评测记录完全一致。"}
      </Notice>
      <section aria-labelledby="current-acceptance">
        <h2 id="current-acceptance">配置核对</h2>
        <details className="ops-sheet ops-comparison">
          <summary>
            <strong>{matched} / {checks.length} 项匹配</strong>
            <span className="ops-segments" aria-hidden="true">
              {checks.map((row) => (
                <i key={row.field} data-tone={row.matches ? "healthy" : row.current && row.evaluated ? "warning" : "neutral"} />
              ))}
            </span>
            <span>核对明细</span>
          </summary>
          <dl className="ops-pairs">
            {checks.map((row) => (
              <div key={row.field}>
                <dt>{fieldLabels[row.field]}</dt>
                <dd>{row.matches ? "匹配" : !row.current ? "运行配置未提供" : !row.evaluated ? "评测配置未记录" : "不同"}</dd>
              </div>
            ))}
          </dl>
        </details>
      </section>
    </>
  );
}

export default async function RagAcceptancePage() {
  const profile = await fetchRagProfile();
  const scores = [
    ["证据召回率 (Recall@20)", release.retrieval["recall@20"]],
    ["事实句引用完整性", release.generation.citation_coverage],
    ["段落支持达标率", release.generation.support_supported],
  ] as const;
  return (
    <OperationsFrame page="quality">
      {profile.state === "ready" ? <ProfileComparison current={profile.snapshot} /> : (
        <Notice tone="neutral" title="当前配置待验收" action={<RetryRead />}>运行配置暂时无法读取</Notice>
      )}
      <section aria-labelledby="archived-gate">
        <div className="ops-heading">
          <h2 id="archived-gate">历史评测基线</h2>
          <a href="/eval">查看历史评测详情 →</a>
        </div>
        <div className="ops-sheet">
          <div className="ops-archive">
            <span className="ops-status" data-tone={historicalReleasePassed ? "healthy" : "danger"}>
              {historicalReleasePassed ? "历史基线通过" : "历史基线未通过"}
            </span>
            <span>{release.snapshot.generationModel} · {release.generation.questions} 题 · 语料截至 {release.snapshot.cutoff.split("T")[0]}</span>
          </div>
          <dl className="ops-scores">
            {scores.map(([label, score]) => (
              <div key={label}><dt>{label}</dt><dd>{percent.format(score)}</dd></div>
            ))}
          </dl>
        </div>
      </section>
    </OperationsFrame>
  );
}
