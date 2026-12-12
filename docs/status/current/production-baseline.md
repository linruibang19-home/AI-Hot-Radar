# AI Hot Radar 当前生产基线

> 截至：2026-12-07 23:41（北京时间）。这是迁移核验快照，不是实时承诺。
> 运行指标随调度更新，实时值见 [运行状态](https://aihotradar.online/ops)。

## 1. 运行版本

| 项目 | 核验结果 |
|---|---|
| 线上入口 | [aihotradar.online](https://aihotradar.online) |
| 主机迁移 | 新机 `47.76.129.118` 已上线应用。旧机 `47.76.83.52` 停止业务写入，过渡期由旧入口转发到新机 |
| 新机资源 | 香港 Ubuntu 22.04.5，x86_64，2 核，约 4 GiB 内存，40 GiB 系统盘与 2 GiB swap |
| 生产 checkout 和 AI Service 镜像 | `ea4399d328e342cdecee1f10a54c29dd2d631577`。Pipeline、Scheduler 和 Monitor 共用该 AI Service 镜像 |
| Web 镜像 | `b2764b713ff77e5615d84d34fad736c70a47ca76` |
| Core API 镜像 | `8662736f68c5309157e6862c9ef732c7f2923848` |
| 数据库 | PostgreSQL 16.15、pgvector 0.8.7、Flyway V028，HNSW 索引有效 |

仓库新增 Flyway V029，为运维信源快照添加最近调度轮询索引。生产迁移待发布验收。

迁移沿用旧机实际运行的业务镜像，组成由新机 Compose 本地覆盖固定。后续换版按独立发布验收。参见 [镜像发布记录](https://github.com/linruibang19-home/AI-Hot-Radar/actions/workflows/release.yml)与[迁移作业手册](../../design/server-migration-runbook.md)。

## 2. 数据对账与运行验收

冻结旧机写入后生成最终转储，由两台机器加密直传并校验 SHA-256。以下为切换点数据，新旧数据库逐项一致。

| 核验项目 | 结果 |
|---|---:|
| 登记信源 / 允许调度 / 运行态 ACTIVE | 152 / 141 / 134（调度和运行态为冻结前抽样） |
| 数据库内容记录 | 17,925 |
| 分块总量 / 活跃分块 | 113,536 / 113,456 |
| 事件记录 | 3,861 |
| 已发布报告 | 152 |
| 已保存问答 | 265 |
| 报告订阅 | 3 |

- 通过新机 IP、保留正式域名校验了 HTTPS 证书。首页、资讯、报告、问答、运行状态等 10 项 HTTP 200，内部管理路径仍为 404。
- 新机 10 个容器均已启动，初次检查重启及 OOM 均为零。新机记录到首批 10 次成功采集。
- 新机真实问答调用 `MiniMax-M4`，返回并保存了 1 条引用。DeepSeek 备用配置随生产环境一并迁移。参见[问答验收记录](https://aihotradar.online/ask/5863322c-1d68-4b95-a6cc-e8498c14bc83)及 [ADR-0040](../../adr/0040-generation-failover-to-deepseek.md)。

## 3. 域名与备份

- 过渡期间，解析到旧 IP 的请求由旧 Caddy 转发到新机。公网切换以 DNSPod 权威记录和目标 IP 的 TLS 验收为准。
- 新机已保留最终 V028 转储及 SHA-256，备份账号可读取。Windows 拉取任务已更换目标，沿用最近 7 份加 8、9、10 月各 1 份的保留规则。异地拉取以实际文件和校验结果确认。
- 生产配置另行加密保管。数据库为业务事实源，Redis 保存可重建的缓存、限流和短期状态。

[前次旧机基线](https://github.com/linruibang19-home/AI-Hot-Radar/blob/a3ade4d8e60a0644edbf32163e3473d32f349e4f/docs/status/current/production-baseline.md)保留迁移前检查和旧转储演练证据。
