# AI Hot Radar 当前生产基线

> 截至：2026-12-07 02:32（北京时间）。这是只读核验快照，不是实时承诺。
> 运行指标随调度更新，实时值见 [运行状态](https://aihotradar.online/ops)。

## 1. 代码与运行版本

| 项目 | 已核验事实 |
|---|---|
| 线上入口 | [aihotradar.online](https://aihotradar.online) |
| 生产 checkout 与镜像 | `67e645caba7109533612d74adf79c6749d2ca655`，来自 [PR #82](https://github.com/linruibang19-home/AI-Hot-Radar/pull/82) 的功能分支 |
| GitHub `main` | 核验时为 `4bd29a2608e2cd8ba2615144abc49bf03d6cc2c4`，PR #82 仍为草稿 |
| 运行进程 | Compose 共 10 个容器。Web、Core API、AI Service、Pipeline、Scheduler、Monitor 使用该 SHA 对应的三张镜像 |
| 数据库 | PostgreSQL 16 + pgvector，已应用至 Flyway V027 |
| 登记信源 / 允许调度 / 运行态 ACTIVE | 152 / 141 / 133（首项为当前注册表；后两项是本快照实测，当时生产登记 151 条） |
| 流量入口 | Caddy 处理 HTTPS。Core API、AI Service、PostgreSQL、Redis 走内部网络 |

生产发布以 checkout 和实际容器镜像的 SHA 为准。发布证据见
[该提交的 CI](https://github.com/linruibang19-home/AI-Hot-Radar/actions/runs/47680120550)、
[镜像构建记录](https://github.com/linruibang19-home/AI-Hot-Radar/actions/runs/47682998685)
和 [部署与回滚手册](../../handbook/14-deployment-security-ops.md)。

## 2. 生成模型与运行证据

- PostgreSQL 在 02:11:34 激活默认模型 `MiniMax-M4`，配置版本为 2。生产通过 MiniMax 官方
  Anthropic Messages 端点生成，DeepSeek `deepseek-v4-flash` 为备用。供应商凭据由服务器配置注入。
- 下表为切换后至 02:29:40 在 `llm_usage` 中按实际模型和操作统计的成功调用。该窗口内这四类
  调用均记录为 `MiniMax-M4`。

| 业务 | 成功调用 | 业务产物 |
|---|---:|---|
| 内容结构化 | 2 | 2 条内容记录了 MiniMax 结构化模型 |
| 精选推荐 | 2 | 2 条有效精选记录了 MiniMax 推荐理由模型 |
| 报告生成 | 2 | 周报、月报各 1 份，状态均为 `PUBLISHED` |
| RAG 问答 | 1 | [线上问答记录](https://aihotradar.online/ask/467f3ebc-e4ad-450a-8309-5434d49849be)，引用可回到原文 |

上一份日报在切换前由 DeepSeek 生成。DeepSeek 备用已完成真实调用的隔离验证；
截至该采样点，生产用量中尚未观察到因额度或故障触发的自然切换。具体触发条件、核验和回滚
见 [ADR-0040](../../adr/0040-generation-failover-to-deepseek.md)及
[生成模型运维手册](../../handbook/23-provider-credentials-and-model-config.md)。

## 3. 业务边界

- 公开列表展示已结构化且中文标题和摘要完整的内容，正文保留在证据层。
- RAG 引用原始 `content_chunk`，服务端绑定引用与原文 URL，证据不足时部分回答或拒答。
- Embedding 和重排由各自的端点和模型提供。报告邮件只读取 `PUBLISHED` 快照。
- PostgreSQL 保存内容、调度状态、报告、问答和用量；Redis 保存可重建缓存、限流及短期状态。
- `/eval` 展示版本化质量评测，`/ops` 展示运行指标。

## 4. 后续验收

备用日额度由候选版本的 Flyway V028 引入。本快照时生产已应用至 V027。

继续通过只读用量与业务产物核对下一次生产自然切换及恢复。代码任务状态见
[路线图与任务卡](../../spec/08-roadmap-ai-ide.md)。早期交付记录保留在
[发布证据目录](../evidence/)。
