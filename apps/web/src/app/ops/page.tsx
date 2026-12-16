import { fetchRagStats } from "@/lib/rag-stats";
import { record, records } from "@/lib/public-read";
import { withPublicRead } from "@/lib/read-page";

import type { Metadata } from "next";

/**
 * Cost and latency, from production rows rather than a benchmark.
 *
 * The offline latency run sampled 24 questions on one afternoon. This is every
 * question anyone has actually asked, which is a different and more honest
 * distribution — it includes the slow tail that a benchmark schedules away.
 *
 * Money is labelled an estimate throughout, because the provider reports tokens
 * and a configured price table converts them. Tokens are provider-reported and
 * are not estimates; the two must not be presented as equally solid.
 */

export const metadata: Metadata = {
  title: "运行状态",
  description:
    "真实运行数据：provider 上报的 token、按配置价目表估算的成本、线上 p50/p95。",
};

export const dynamic = "force-dynamic";

interface Stats {
  cost: {
    days: number;
    rates: Record<string, number>;
    snapshotCalls: number;
    legacyCalls: number;
    operations: {
      operation: string;
      model: string;
      calls: number;
      promptTokens: number;
      completionTokens: number;
      cachedTokens: number;
      failed: number;
      avgLatencyMs: number;
      estimatedCny: number;
      cnyPerCall: number;
      rates: Record<string, number>;
      rateSource: "model_snapshot" | "legacy_fallback";
    }[];
    totalEstimatedCny: number;
    /** Split apart deliberately: evaluation is what measuring the product
        cost, not what running it cost, and a headline that adds them is a
        number nobody can act on. */
    servingCny: number;
    evaluationCny: number;
  };
  latency: {
    days: number;
    queries: number;
    p50Ms: number;
    p95Ms: number;
    p99Ms: number;
    maxMs: number;
    sloP95Ms: number;
    sloStatus: "ok" | "breached" | "insufficient_data";
    refused: number;
    refusalRate: number;
    stages: {
      stage: string;
      samples: number;
      p50Ms: number;
      p95Ms: number;
      p99Ms: number;
      sloP95Ms: number;
      sloStatus: "ok" | "breached" | "insufficient_data";
      shareOfP50: number;
    }[];
  };
  retrieval: {
    days: number;
    queries: number;
    candidates: number;
    outcomes: { outcome: string; count: number }[];
    citedByChannel: Record<string, number>;
    sparseOnlyShare: number | null;
    citedFusedRankMedian: number | null;
    citedFusedRankMax: number | null;
    citedBeyondTop10: number;
  };
  cache: {
    counts: Record<string, number>;
    indexed: number;
    threshold: number;
    answerTtlSeconds: number;
    hitRate: number;
    embeddingHitRate: number;
  };
  corpus: {
    items: number;
    chunks: number;
    embedded: number;
    activeSources: number;
    citations: number;
    multiSourceStories: number;
  };
}

const OPERATIONS: Record<string, string> = {
  enrich: "内容结构化",
  recommend: "推荐理由",
  rag_answer: "RAG 问答生成",
  // Recorded separately from the line above. Evaluation calls the same
  // generator with the same prompt and costs exactly as much, but it is not
  // what the site cost to run — before the split, 62% of the "RAG answer"
  // line was evaluation.
  rag_answer_eval: "RAG 评测（非线上）",
  report: "报告生成",
};

const STAGES: Record<string, string> = {
  plan: "查询规划",
  embed: "问题嵌入",
  dense: "稠密召回",
  sparse: "关键词召回",
  fuse: "RRF 融合",
  rerank: "交叉编码器重排",
  select: "证据选择",
  parent: "父块展开",
  generate: "生成回答",
  support: "引用支持度打分",
  numeric_audit: "高风险数值关系审计",
  cache: "缓存查询",
};

/** What each trace outcome means. The three "dropped" reasons are recorded
    separately because they are different decisions — collapsing them into one
    `dropped` would make "which stage should I tune" unanswerable. */
const OUTCOMES: Record<string, string> = {
  cited: "进入证据集，且答案引用了它",
  evidence_uncited: "进入证据集，但答案没用上",
  dropped_document_cap: "同一篇文章已超额（单篇霸榜保护）",
  dropped_story_fold: "同一事件已有代表（四家媒体报道同一件事只算一条）",
  dropped_budget: "证据位已满（上限 10 条）",
  ranked_out: "重排后排名不够靠前",
};

/** The stages that leave the machine. Everything else is local SQL.
    `support` is a reranker call per citation, issued concurrently. */
const EXTERNAL = new Set([
  "embed",
  "rerank",
  "generate",
  "numeric_audit",
  "support",
]);

const SLO_LABELS = {
  ok: "达标",
  breached: "超标",
  insufficient_data: "样本不足",
} as const;

function ms(value: number) {
  return value >= 1000 ? `${(value / 1000).toFixed(1)}s` : `${value}ms`;
}

export default withPublicRead(async function OpsPage() {
  const stats = await fetchRagStats<Stats>((body) =>
    record(body) && record(body.cost) && records(body.cost.operations)
    && typeof body.cost.servingCny === "number" && typeof body.cost.evaluationCny === "number"
    && record(body.latency) && records(body.latency.stages)
    && record(body.cache) && record(body.cache.counts) && record(body.corpus)
    && record(body.retrieval) && records(body.retrieval.outcomes),
  );

  const { cost, latency, corpus, cache, retrieval } = stats;
  const slowestStage = latency.stages
    .filter((stage) => stage.sloStatus !== "insufficient_data")
    .sort((left, right) => right.p95Ms - left.p95Ms)[0];

  return (
    <>
      <header className="page-head">
        <h1 className="page-title">运行状态</h1>
        <p className="page-subtitle">近 {cost.days} 天的调用量、延迟与成本</p>
      </header>

      <section
        className="quality-hero"
        aria-labelledby="operations-conclusion-title"
      >
        <div className="quality-hero-head">
          <div>
            <h2 id="operations-conclusion-title">
              问答延迟 p95
            </h2>
          </div>
          <span
            className={`state ${latency.sloStatus === "ok" ? "verdict-pass" : "verdict-mixed"}`}
          >
            {SLO_LABELS[latency.sloStatus]}
          </span>
        </div>
        <p>
          近 {latency.days} 天 · {latency.queries} 次问答。
          {slowestStage && (
            <>达到样本门槛的阶段中，{STAGES[slowestStage.stage] ?? slowestStage.stage}
              的 p95 最高（{ms(slowestStage.p95Ms)}，{slowestStage.samples} 次）。</>
          )}
        </p>
      </section>

      <div className="stat-row">
        <div className="stat">
          <div className="stat-value">¥{cost.servingCny.toFixed(2)}</div>
          <div className="stat-label">产品运行成本 · 近 {cost.days} 天</div>
        </div>
        <div className="stat">
          <div className="stat-value">¥{cost.evaluationCny.toFixed(2)}</div>
          <div className="stat-label">评测成本 · 不计入运行</div>
        </div>
        <div className="stat">
          <div className="stat-value">{latency.queries}</div>
          <div className="stat-label">问答次数</div>
        </div>
        <div className="stat">
          <div className="stat-value">{ms(latency.p50Ms)}</div>
          <div className="stat-label">p50 延迟</div>
        </div>
        <div className="stat">
          <div className="stat-value">{ms(latency.p95Ms)}</div>
          <div className="stat-label">
            p95 延迟 · {SLO_LABELS[latency.sloStatus]} / {ms(latency.sloP95Ms)}
          </div>
        </div>
        <div className="stat">
          <div className="stat-value">{ms(latency.p99Ms)}</div>
          <div className="stat-label">p99 延迟</div>
        </div>
      </div>

      {/* Methodology, folded. It explains how the numbers above were
          computed — needed to trust them, not needed to read them. */}
      <details className="quality-method">
        <summary>金额是怎么算的</summary>
        <div className="quality-method-body">
          <p>
            <strong>金额是价目估算，不是供应商账单；token 与延迟是实测。</strong>
            V024 之后每次生成都会保存模型、配置版本和当时的输入/缓存/输出单价，
            后续改价不会篡改历史。更早的{" "}
            {cost.legacyCalls.toLocaleString()} 次调用没有价目快照，仍按 fallback
            （输入 ¥{cost.rates.input}/M · 缓存 ¥{cost.rates.cached_input}/M ·
            输出 ¥{cost.rates.output}/M）回算，并在下表逐行标记。
          </p>
          <p>
            命中缓存的输入 token 按更低费率计价，且它<strong>包含在</strong>
            输入 token 内——两者都按全价算会把缓存记成花钱而不是省钱。
          </p>
        </div>
      </details>

      <section className="eval-section">
        <h2 className="section-title">按操作分解</h2>
        <div className="table-scroll">
          <table className="table eval-table">
            <thead>
              <tr>
                <th>操作</th>
                <th>调用</th>
                <th>输入 token</th>
                <th>其中命中缓存</th>
                <th>输出 token</th>
                <th>平均延迟</th>
                <th>估算成本</th>
                <th>每次</th>
                <th>价格口径</th>
              </tr>
            </thead>
            <tbody>
              {cost.operations.map((row) => (
                <tr key={`${row.operation}-${row.model}`}>
                  <td>
                    <strong>
                      {OPERATIONS[row.operation] ?? row.operation}
                    </strong>
                    <div className="eval-meta">{row.model}</div>
                  </td>
                  <td className="eval-num">{row.calls.toLocaleString()}</td>
                  <td className="eval-num">
                    {row.promptTokens.toLocaleString()}
                  </td>
                  <td className="eval-num">
                    {row.cachedTokens.toLocaleString()}
                    <div className="eval-delta">
                      <span className="eval-up">
                        {row.promptTokens
                          ? `${((row.cachedTokens / row.promptTokens) * 100).toFixed(0)}%`
                          : "—"}
                      </span>
                    </div>
                  </td>
                  <td className="eval-num">
                    {row.completionTokens.toLocaleString()}
                  </td>
                  <td className="eval-num">{ms(row.avgLatencyMs)}</td>
                  <td className="eval-num">¥{row.estimatedCny.toFixed(2)}</td>
                  <td className="eval-num">¥{row.cnyPerCall.toFixed(4)}</td>
                  <td>
                    <span
                      className={`state ${
                        row.rateSource === "model_snapshot"
                          ? "verdict-pass"
                          : "verdict-mixed"
                      }`}
                    >
                      {row.rateSource === "model_snapshot"
                        ? "调用时快照"
                        : "历史 fallback"}
                    </span>
                    <div className="eval-meta">
                      ¥{row.rates.input}/M · ¥{row.rates.cached_input}/M · ¥
                      {row.rates.output}/M
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="eval-section">
        <h2 className="section-title" id="latency-stages">延迟去了哪里</h2>
        <div className="table-scroll">
          <table className="table eval-table">
            <thead>
              <tr>
                <th>阶段</th>
                <th>样本</th>
                <th>p50</th>
                <th>p95 / SLO</th>
                <th>p99</th>
                <th>占单次请求比例</th>
                <th>位置</th>
              </tr>
            </thead>
            <tbody>
              {latency.stages.map((stage) => (
                <tr key={stage.stage}>
                  <td>
                    <strong>{STAGES[stage.stage] ?? stage.stage}</strong>
                    <div className="eval-meta">{stage.stage}</div>
                  </td>
                  <td className="eval-num">{stage.samples}</td>
                  <td className="eval-num">{ms(stage.p50Ms)}</td>
                  <td className="eval-num">
                    {ms(stage.p95Ms)} / {ms(stage.sloP95Ms)}
                    <div className="eval-delta">
                      {SLO_LABELS[stage.sloStatus]}
                    </div>
                  </td>
                  <td className="eval-num">{ms(stage.p99Ms)}</td>
                  <td className="eval-num">
                    {(stage.shareOfP50 * 100).toFixed(1)}%
                  </td>
                  <td>
                    <span
                      className={`state ${EXTERNAL.has(stage.stage) ? "verdict-mixed" : "verdict-none"}`}
                    >
                      {EXTERNAL.has(stage.stage) ? "外部 API" : "本地"}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <details className="quality-method">
          <summary>阶段占比是怎么算的</summary>
          <div className="quality-method-body">
            <p>
              阶段样本数可以少于问答总数：重排在 reranker
              不可用时会被跳过并记为降级，把缺席当成 0
              毫秒平均进去，会报出一次从未发生的提速。
            </p>
            <p>
              比例是<strong>先按每次请求算、再取中位数</strong>，不是「阶段 p50 ÷
              总 p50」。后者拿两个不同样本群的中位数相除——支持度打分只在有引用的
              请求上计时，生成在全部请求上——却把它们当成同一个整体的切片，
              结果是几项加起来 <strong>122.7%</strong>。现在每一格单独成立：
              「在中位数的那次请求里，这个阶段占了多少」。
            </p>
          </div>
        </details>
      </section>

      {/* The cache is the only component here that can be *wrong* rather than
          merely slow, so its numbers sit next to the rules that bound it. */}
      <section className="eval-section">
        <h2 className="section-title">缓存</h2>
        <div className="stat-row">
          <div className="stat">
            <div className="stat-value">
              {(cache.hitRate * 100).toFixed(0)}%
            </div>
            <div className="stat-label">答案命中率</div>
          </div>
          <div className="stat">
            <div className="stat-value">
              {(cache.embeddingHitRate * 100).toFixed(0)}%
            </div>
            <div className="stat-label">嵌入命中率</div>
          </div>
          <div className="stat">
            <div className="stat-value">{cache.counts.exact ?? 0}</div>
            <div className="stat-label">精确命中</div>
          </div>
          <div className="stat">
            <div className="stat-value">{cache.counts.semantic ?? 0}</div>
            <div className="stat-label">语义命中</div>
          </div>
          <div className="stat">
            <div className="stat-value">{cache.counts.miss ?? 0}</div>
            <div className="stat-label">未命中</div>
          </div>
          <div className="stat">
            <div className="stat-value">{cache.indexed}</div>
            <div className="stat-label">近邻索引条目</div>
          </div>
        </div>
        {/* Folded: three design constraints behind the cache keys. The
            「0% 是设计结果」 note below stays visible — a reader looking at
            a 0% tile needs it right there, or they read it as broken. */}
        <details className="quality-method">
          <summary>语义缓存的三条约束（ADR-0017）</summary>
          <div className="quality-method-body">
            <p>
          <strong>资讯语料不能无脑上语义缓存</strong>
          （ADR-0017）。三条约束：答案键里含<strong>语料指纹</strong>
          ，且指纹粒度由 planner 的 `freshness_required` 决定——「最新动态 /
          时间线」绑定到精确语料状态， 其余按天；近邻阈值取{" "}
          <strong>{cache.threshold}</strong> 而不是常见的 0.85， 因为「DeepSeek
          发布了什么」与「OpenAI 发布了什么」在嵌入空间里很近， 阈值放松的后果是
          <strong>自信地回答另一家公司</strong>；<strong>拒答永不缓存</strong>
          ，因为它的含义是「语料里还没有」。 答案 TTL{" "}
          {Math.round(cache.answerTtlSeconds / 60)} 分钟。
        </p>
          </div>
        </details>
        {cache.hitRate === 0 && (cache.counts.miss ?? 0) > 0 && (
          <p className="eval-note">
            答案命中率 0% 是<strong>设计结果，不是缓存坏了</strong>
            ：键里含语料指纹， 而采集每 120
            秒写一次，所以时间型问题几乎必然未命中——这正是它该有的行为。
            对照之下嵌入命中率 {(cache.embeddingHitRate * 100).toFixed(0)}%
            是真的在省钱：
            嵌入是纯函数，同一段文字永远得到同一个向量，没有新鲜度可言。
          </p>
        )}
      </section>

      {/* The golden set is a fixed sample chosen in advance. This is the
          population, and it is allowed to disagree with it. */}
      <section className="eval-section">
        <h2 className="section-title">线上检索行为</h2>
        <p className="eval-note" style={{ marginTop: 0 }}>
          近 {retrieval.days} 天 {retrieval.queries} 次真实提问、
          {retrieval.candidates} 个候选的聚合。
          <strong>90 题黄金集回答不了这一节</strong>——那是事先选定的固定样本，
          这里是总体。
        </p>

        <div className="stat-row">
          <div className="stat">
            <div className="stat-value">
              {retrieval.citedByChannel.dense_only ?? 0}
            </div>
            <div className="stat-label">仅稠密通道找到</div>
          </div>
          <div className="stat">
            <div className="stat-value">
              {retrieval.citedByChannel.sparse_only ?? 0}
            </div>
            <div className="stat-label">仅关键词通道找到</div>
          </div>
          <div className="stat">
            <div className="stat-value">
              {retrieval.citedByChannel.both ?? 0}
            </div>
            <div className="stat-label">两个通道都找到</div>
          </div>
          <div className="stat">
            <div className="stat-value">
              {retrieval.citedFusedRankMedian ?? "—"}
            </div>
            <div className="stat-label">被引证据融合名次中位数</div>
          </div>
          <div className="stat">
            <div className="stat-value">{retrieval.citedBeyondTop10}</div>
            <div className="stat-label">融合名次在 10 名之后</div>
          </div>
        </div>

        <div className="notice">
          {(retrieval.citedByChannel.sparse_only ?? 0) === 0 ? (
            <>
              <strong>一条不好看的实测结果，照登。</strong>{" "}
              混合检索的理由一直是那道 NVFP4 题——正确答案稠密 #14、关键词
              #1、融合 #3。那是真的，但它是<strong>一道题</strong>。 在这{" "}
              {retrieval.queries} 次真实提问产生的{" "}
              {(retrieval.citedByChannel.dense_only ?? 0) +
                (retrieval.citedByChannel.both ?? 0)}{" "}
              条被引证据里，关键词通道<strong>没有一次</strong>
              是唯一找到它的那个通道。 这与 B13 的结论一致：稠密通道一直在兜底。
              轶事不是比率——这一节存在的意义就是把它变成比率，哪怕数字难看。
            </>
          ) : (
            <>
              被引证据中有{" "}
              <strong>
                {((retrieval.sparseOnlyShare ?? 0) * 100).toFixed(1)}%
              </strong>{" "}
              只有关键词通道找到。这是混合检索在真实流量上的收益率，而不是一道示例题。
            </>
          )}
        </div>

        <div className="notice">
          <strong>重排确实在干活。</strong> 被引证据的融合名次中位数是{" "}
          <strong>{retrieval.citedFusedRankMedian ?? "—"}</strong>，最深到过第{" "}
          {retrieval.citedFusedRankMax ?? "—"} 名，其中{" "}
          <strong>{retrieval.citedBeyondTop10}</strong> 条融合后排在 10 名之外。
          如果被引的都已经在前三，交叉编码器就不值它占的那 28% 延迟。
        </div>

        <div className="table-scroll">
          <table className="table">
            <thead>
              <tr>
                <th>候选去向</th>
                <th className="eval-num">条数</th>
                <th>含义</th>
              </tr>
            </thead>
            <tbody>
              {retrieval.outcomes.map((row) => (
                <tr key={row.outcome}>
                  <td>
                    <code>{row.outcome}</code>
                  </td>
                  <td className="eval-num">{row.count}</td>
                  <td className="eval-meta">{OUTCOMES[row.outcome] ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="eval-section">
        <h2 className="section-title">语料规模</h2>
        <div className="stat-row">
          <div className="stat">
            <div className="stat-value">{corpus.items.toLocaleString()}</div>
            <div className="stat-label">内容条目</div>
          </div>
          <div className="stat">
            <div className="stat-value">{corpus.chunks.toLocaleString()}</div>
            <div className="stat-label">检索分块</div>
          </div>
          <div className="stat">
            <div className="stat-value">
              {corpus.chunks
                ? ((corpus.embedded / corpus.chunks) * 100).toFixed(0)
                : 0}
              %
            </div>
            <div className="stat-label">已向量化</div>
          </div>
          <div className="stat">
            <div className="stat-value">{corpus.activeSources}</div>
            <div className="stat-label">ACTIVE 信源</div>
          </div>
          <div className="stat">
            <div className="stat-value">
              {corpus.citations.toLocaleString()}
            </div>
            <div className="stat-label">已生成引用</div>
          </div>
          <div className="stat">
            <div className="stat-value">{corpus.multiSourceStories}</div>
            <div className="stat-label">多信源事件</div>
          </div>
        </div>
      </section>
    </>
  );
});
