import type { Metadata } from "next";
import { headers } from "next/headers";
import evaluation from "@/data/eval-summary.json";
import { fetchRagProfile } from "@/features/operations/rag-profile-api";
import { compareProfiles, releaseVerdict } from "@/features/operations/status";
import type { ModelProfile } from "@/features/operations/status";
import { Stats } from "@/features/operations/Stats";
import { historicalReleasePassed } from "@/lib/rag-release";
import "@/features/operations/workbench.css";

export const metadata: Metadata = { title: "问答验收", robots: { index: false, follow: false } };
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
  return (
    <section className="ops-panel" aria-labelledby="current-acceptance">
      <div className="ops-section-heading">
        <h2 id="current-acceptance">当前配置验收</h2>
        <span className="ops-status" data-tone={verdict.tone}>{verdict.label}</span>
      </div>
      <p>核对 AI Service 的主用问答配置与冻结评测记录。</p>
      <table className="ops-profile-table">
        <thead><tr><th scope="col">核对项</th><th scope="col">运行配置</th><th scope="col">评测记录</th><th scope="col">结果</th></tr></thead>
        <tbody>
          {compareProfiles(current, release.profile).map((row) => (
            <tr key={row.field}>
              <th scope="row">{fieldLabels[row.field]}</th>
              <td>{row.current ? <code>{row.current}</code> : "未提供"}</td>
              <td>{row.evaluated ? <code>{row.evaluated}</code> : "未记录"}</td>
              <td>{row.matches ? "匹配" : row.current && row.evaluated ? "不同" : "缺少信息"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

export default async function RagAcceptancePage() {
  const profile = await fetchRagProfile((await headers()).get("authorization"));
  return (
    <section className="ops-surface ops-main ops-live" aria-labelledby="acceptance-title">
      <header className="ops-header"><h1 id="acceptance-title">问答验收</h1></header>
      {profile.state === "forbidden" ? (
        <section className="ops-panel"><h2>需要运维只读权限</h2></section>
      ) : (
        <>
          {profile.state === "ready" ? <ProfileComparison current={profile.snapshot} /> : (
            <section className="ops-panel">
              <h2>运行配置暂时无法读取</h2>
              <p>当前配置待验收。</p>
            </section>
          )}
          <section className="ops-panel" aria-labelledby="archived-gate">
            <div className="ops-section-heading">
              <h2 id="archived-gate">历史评测基线</h2>
              <span className="ops-status" data-tone={historicalReleasePassed ? "healthy" : "danger"}>
                {historicalReleasePassed ? "历史基线通过" : "历史基线未通过"}
              </span>
            </div>
            <p>{release.snapshot.generationModel} · {release.generation.questions} 题 · 语料截至 {release.snapshot.cutoff.split("T")[0]}</p>
            <Stats items={[
              { label: "证据召回率", value: percent.format(release.retrieval["recall@20"]), note: "主集 Recall@20" },
              { label: "事实句引用完整性", value: percent.format(release.generation.citation_coverage), note: "冻结黄金集" },
              { label: "段落支持达标率", value: percent.format(release.generation.support_supported), note: "冻结黄金集" },
            ]} />
            <p><a href="/eval">查看历史评测详情</a></p>
          </section>
        </>
      )}
    </section>
  );
}
