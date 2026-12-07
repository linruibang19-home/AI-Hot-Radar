# AI Hot Radar 当前生产基线

> 截至：2026-12-07 晚间（北京时间）。这是核验快照，不是实时承诺。运行指标随调度更新，实时值见 [运行状态](https://aihotradar.online/ops)。

## 1. 线上版本与资源

| 项目 | 核验结果 |
|---|---|
| 线上入口 | [aihotradar.online](https://aihotradar.online)，首页、报告、问答、运行状态和 RAG 质量页均返回 HTTP 200 |
| 主机 | Ubuntu 22.04.5，x86_64，2 核，约 4 GiB 内存，40 GiB 系统盘，核验时 88% 已用、约 4.6 GiB 可用 |
| 生产 checkout 和 AI Service 镜像 | `ea4399d328e342cdecee1f10a54c29dd2d631577`。Pipeline、Scheduler 和 Monitor 使用同一 AI Service 镜像 |
| Web 镜像 | `b2764b713ff77e5615d84d34fad736c70a47ca76` |
| Core API 镜像 | `8662736f68c5309157e6862c9ef732c7f2923848` |
| 容器 | 10 个运行中，当前容器重启计数均为 0 |
| 数据库 | PostgreSQL 16.15、pgvector 0.8.7、Flyway V028，业务库约 4.44 GiB |

GitHub `main` 在上述生产 checkout 之后已合并 CSS 清理、RAG 分数归一化和问答前端去重、单信源采集总时限及 RAG 统计请求去重。迁移前以实际运行的镜像和数据库版本为准。参见 [仓库提交](https://github.com/linruibang19-home/AI-Hot-Radar/commits/main/)及 [镜像发布记录](https://github.com/linruibang19-home/AI-Hot-Radar/actions/workflows/release.yml)。

## 2. 数据与业务

| 核验项目 | 结果 |
|---|---:|
| 登记信源 / 允许调度 / 运行态 ACTIVE | 152 / 141 / 134 |
| 数据库内容记录 | 17,918 |
| 有效检索分块 | 113,448 |
| 事件记录 | 3,858 |
| 已发布报告 | 152（127 日、20 周、5 月） |
| 已保存问答 | 265 |

按数据库统计，核验前一小时有 248 次成功采集。过去 6 小时的生成用量记录中有 78 次 `MiniMax-M4` 调用。备用模型与预算机制见 [ADR-0040](../../adr/0040-generation-failover-to-deepseek.md)和[模型运维手册](../../handbook/23-provider-credentials-and-model-config.md)。

PostgreSQL 保存内容、调度状态、报告、问答和用量。Redis 保存可重建缓存、限流和短期状态。RAG 引用仍由服务器绑定原始分块和原文链接。

## 3. 迁移前状态

- 旧机最新转储于北京时间 12 月 7 日 04:23 开始，约 04:30 完成，大小约 1.69 GiB。已在旧机通过 SHA-256 和归档目录检查。
- 本机已验收北京时间 12 月 6 日 04:17 开始的转储：SHA-256 匹配，隔离 pg_restore 正常结束，7 张业务表行数与归档一致，向量索引和读取正常。
- 已核对两份转储均为 Flyway V027，现库为 V028。正式切换应使用最新一致性转储；若只能使用 V027 转储，需先在目标机验证 Flyway 升级到 V028。
- 本机每日 03:30 拉取任务早于上述备份完成时间。迁移时应在目标机拉取指定转储并以校验结果验收，同时更新本机拉取目标并验证新时序。
- 当前 Compose 环境文件已另存为本机用户账户可解密的加密副本。迁移时需保留与数据库密文配套的 `LLM_CREDENTIAL_MASTER_KEY` 和现有订阅令牌密钥。
- 新机已完成 SSH 和系统规格核验。安装运行环境、在目标机恢复演练、DNS 切换及正式业务验收见 [迁移作业手册](../../design/server-migration-runbook.md)。

[前次基线](https://github.com/linruibang19-home/AI-Hot-Radar/blob/0e25c246c8d81d6c71921c5e0875492024065e2f/docs/status/current/production-baseline.md)保留 MiniMax 切换当时的实测证据。
