# 08｜开发路线与 AI IDE 执行规范

文档 ID：`AHR-ROADMAP-800`

## 1. 执行原则

Codex、Claude Code、Cursor 使用同一套规格，不为不同工具维护互相冲突的需求。根目录
`AGENTS.md` 是唯一、工具无关的执行约束入口；各工具直接读取它，不再跟踪额外指针文件。

每次开发只领取一个可验收任务卡，步骤为：

```text
读取总规格与专项文档
→ 检查现有代码/测试/迁移
→ 写最小实施计划
→ 实现与测试
→ 运行该任务验收命令
→ 更新文档/ADR
→ 汇报变更、证据、风险与下一步
```

## 2. 里程碑

### M0｜工程骨架（3–5 天）

- monorepo 目录；
- Next.js、Spring Boot、FastAPI 健康检查；
- PostgreSQL + pgvector、Redis、Docker Compose；
- Flyway、统一 request ID、基础 OTel；
- OpenAPI/JSON Schema 生成链路；
- CI lint/test/build。

验收：一条命令启动；三服务 health 通过；空库迁移成功；契约生成无 diff。

### M1｜真实信源与原始入库（5–8 天）

- 导入 `sources.yaml` 与 `social-watchlist.yaml`，但社交目标默认关闭；
- 实现 RSS/Atom、Docs Changelog、GitHub Release API、arXiv 与 Article Fulltext adapter；
- source cursor、ETag/Last-Modified、crawl run；
- URL 规范化、raw_document、outbox；
- 重试、限流、SSRF 防护和 fixture 测试；
- 后台信源/任务只读页。

验收：Wave A 至少 50 个一手源通过探测，至少 30 个真实源连续运行 24h；其中 20 个完成文章全文或完整 Release 解析；重复执行不重复入库；304 正常；可定位失败。

### M2｜内容加工与网站（8–12 天）

- 正文抽取和结构切块；
- 完全/近似重复；
- LLM JSON 结构化、实体/主题归一；
- 质量评分和精选；
- 首页、全部动态、详情、搜索、主题、后台重跑；
- 日报生成与测试邮件。

验收：500 条真实内容；页面端到端；模型不可用时已有内容仍可浏览。

### M3｜Story 与热点（5–8 天）

- 候选生成、聚类、主来源、独立信源；
- Story 详情和时间线；
- 合并/拆分/锁定；
- 热度算法；
- report 从 Story 生成；
- 根据压测决定是否引入 RabbitMQ。

验收：100 个 Story 人工抽检达到 `AHR-KPI-003`；人工锁定不被自动覆盖。

### M4｜RAG MVP（8–12 天）

- story/item/passage Embedding；
- Planner 与 RetrievalPlan；
- SQL/FTS/Vector 召回、RRF、Rerank；
- Story 折叠、上下文扩展、证据选择；
- SSE、引用绑定、拒答；
- 80+ 题黄金集和回归报告。

验收：达到 RAG 发布门禁；所有事实引用可跳回 passage 和原文。

### M5｜上线与增强（5–8 天）

- 域名、HTTPS、备份、监控和告警；
- 邮件订阅、退订、投递记录；
- 周报/月报；
- 增量 API、RSS 输出；
- 性能、故障和恢复演练；
- 版权/隐私/关于/下架页面。

## 3. 第一批任务卡

### TASK-M0-001｜初始化仓库

**输入**：本规格书。  
**允许修改**：根目录、`apps/**`、`infra/**`、CI。  
**禁止**：开始写业务页面、引入 Kafka/Kubernetes。  
**完成标准**：三个服务、Compose、health、README 启动说明和 CI。

### TASK-M1-001｜信源模型与 RSS Adapter

**读取**：`03-data-ingestion.md`、`09-source-registry-fulltext.md`、`config/sources.yaml`、`config/social-watchlist.yaml`。  
**产出**：Flyway 表、source loader、adapter、cursor、fixture、集成测试。  
**关键测试**：同 feed 重放、更新条目、缺失 guid、文章回源、正文质量门禁、304、429、超时、非法 URL。

### TASK-M1-002｜全文回源与信源健康门禁

**读取**：`09-source-registry-fulltext.md`、`07-quality-security-ops.md`。  
**产出**：profile adapter、站点 fixture、正文质量评分、CONFIGURED/PROBING/ACTIVE/DEGRADED/QUARANTINED 状态机、`source-health.json`。  
**完成标准**：不得把 RSS/搜索摘要计入全文；Wave A 20 个来源最新 3 篇中至少 2 篇正文合格；失败来源自动降级且保留原因。

### TASK-M1-003｜GitHub、Changelog、arXiv 与公开 API

**读取**：`10-source-adapter-implementation.md`、`config/ingestion-profiles.yaml`、`config/site-overrides.yaml`。  
**产出**：GitHub Releases 分页/限额 Adapter、Changelog revision diff、arXiv HTML/PDF、Hugging Face model card、OpenAlex 元数据 Adapter。  
**关键测试**：GitHub Link 分页/ETag/空 body，Changelog heading 更新，arXiv HTML 缺失转 PDF，模型卡 404，OpenAlex cursor；所有 fixture 均可离线重放。  
**完成标准**：每类至少 2 个真实 canary（OpenAlex 1 个即可），原始响应、字段映射、游标与错误分类可追溯。

### TASK-M2-001｜内容加工契约

**产出**：Pydantic schema、JSON Schema、Java generated DTO、Prompt v1、失败修复一次、dead-letter。  
**禁止**：解析失败时把自由文本直接写进结构化列。

### TASK-M4-001｜RAG 检索基线

**产出**：黄金集、SQL/FTS baseline、Vector baseline、RRF、离线报告。  
**顺序**：先测 baseline，再加 reranker；不得只展示几个主观示例宣布有效。

### TASK-M5-001｜发布基线整合与全量门禁

**状态**：✅ 2026-08-11 完成；验收记录见 `docs/archive/project-status.md` §0。
**读取**：`07-quality-security-ops.md`、`11-end-to-end-runbook.md`、
`12-delivery-index.md`、`docs/archive/project-status.md`。
**输入**：当前已由 Docker Compose 实测运行的最新开发分支。
**产出**：以最新开发提交为起点的正式发布候选基线、可重复的全量验收记录，
以及与实测结果一致的状态文档。
**关键测试**：Python pytest/mypy、Java Maven test、Web typecheck/lint/unit、
契约生成无 diff、Compose 服务健康、数据库迁移与核心页面/API smoke。
**完成标准**：所有门禁通过；失败项有根因和修复证据；发布候选可 fast-forward
纳入 `main`；不打印或提交 `.env`，不推送远端，不执行生产部署。

### TASK-M4-002｜RAG 专项黄金集与引用发布门禁

**状态**：✅ 2026-08-11 完成。15 题专项集、8 个真实近邻噪声、同候选快照 A/B、
90 题检索/生成回归、数值关系审计与逐题人工 P0 核验均已落地；证据见
`docs/status/evidence/rag-specialist-audit-20260811.md`。Planner 的 query-type 代理经扫描确认
在当前语料上不可操作，未用默认关闭的 LLM 结果冒充线上门禁通过。
**读取**：`04-rag-agent-design.md`、`07-quality-security-ops.md`、
`docs/archive/m4-rag-evaluation.md`、`data/golden/README.md`、
`docs/status/evidence/rag-product-readiness-20260810.md`。
**输入**：现有 90 题黄金集、ENTITY/B15/GEN 基线和线上 `rag_query` 证据链。
**产出**：中文厂商名到英文产品/模型的专项黄金集、噪声敏感性样本、同候选快照
的重排 A/B、关键问题逐条人工引用核验，以及可阻断发布的回归结果。
**边界**：先用专项集证明召回缺口；只有缺口成立才试验查询改写。改写只能新增
候选，不得改变冻结的原始问题、实体、时间窗或覆盖原始查询结果。
**完成标准**：每个样本均由原始 passage 人工核验；关键问题不存在“引用存在但
不支持结论”的 P0；回归绑定 `eval_run_id`、候选快照、模型/配置版本，结果可复现。

### TASK-M4-003｜RAG 上线前安全与性能稳定性

**状态**：✅ 2026-08-11 完成。安全边界、凭据 fail-closed、供应商快速失败、分阶段
p95/p99 SLO、全库门禁与当前镜像 smoke 均已验证；服务器依赖项按边界保留。证据见
`docs/status/evidence/rag-security-performance-20260811.md`。
**读取**：`04-rag-agent-design.md`、`07-quality-security-ops.md`、
`docs/status/evidence/rag-product-readiness-20260810.md`、ADR-0017、ADR-0023、ADR-0024。
**输入**：当前公开问答入口、原始网页证据、三类供应商调用、`rag_query.metrics` 与
08-11 全量延迟证据。
**产出**：不可信证据提示边界、最终答案凭据泄漏 fail-closed、可配置且有界的供应商
超时/尝试次数、分阶段 p95/p99 SLO 判定、Compose 当前源码全量门禁。
**边界**：不按关键词删除安全类文章；不引入新中间件；没有第二供应商真实配置与回归时
不宣称备用模型已完成；密钥轮换、DNS/TLS、真实告警和恢复演练留到服务器就绪后执行。
**完成标准**：安全 canary、超时/重试和 SLO 单测通过；Ruff、全库 mypy、全量 pytest
通过；Compose 服务健康，公开 API smoke 无回归。

### TASK-M4-004｜RAG 问答界面精修与可信引导

**状态**：✅ 2026-08-11 完成；验收记录见
`docs/status/evidence/rag-ui-polish-20260811.md`。
**读取**：`06-frontend-spec.md`、`04-rag-agent-design.md`。
**输入**：现有 `/ask` 多轮对话、示例问题、证据质量与引用交互。
**产出**：不改变页面骨架的空状态层级、能力边界提示、示例问题布局、输入区视觉与
键盘焦点精修，以及对应的前端回归测试。
**边界**：保留侧栏、标题、对话头、答案卡片和引用结构；不引入新组件库或整页重做；
不得用“智能”“准确”等无法验证的宣传词替代具体产品能力。
**完成标准**：空状态在桌面与移动端均无大面积无意义留白；一眼可见原文引用、时间范围
和证据不足拒答三项边界；typecheck、lint、unit 与 production build 通过；Docker 当前
镜像 `/ask` 可访问且包含新版可信提示。

### TASK-DOC-001｜发布候选文档与交接收口

**状态**：✅ 2026-08-11 完成；当前交接见
`docs/archive/handoff-20260811.md`。
**读取**：`README.md`、`12-delivery-index.md`、`docs/archive/project-status.md`、
`docs/archive/handoff-20260810.md` 以及 08-11 三份 RAG 验收记录。
**输入**：当前 Git 分支/提交、Docker Compose 运行态、数据库实测快照与本轮门禁结果。
**产出**：更新总入口、交付索引、累计项目状态和新的当前交接文档；旧交接保留为历史记录。
**完成标准**：当前分支、数据量、测试数、RAG 门禁、报告状态和剩余任务在各入口口径一致；
不把服务器权限事项、人工视觉验收或未来产品化能力写成已完成。

### TASK-M5-002｜报告阅读体验与结构化只读模型

**状态**：🟡 2026-08-11 实现与自动化验收完成，Chrome 视觉门禁待补；证据见
`docs/status/evidence/report-reader-20260811.md`。
**读取**：`01-product-requirements.md`、`06-frontend-spec.md`、
`docs/archive/handoff-20260811.md`。
**输入**：现有 daily/weekly/monthly DRAFT 报告、`report_item` 证据关系和当前报告路由。
**产出**：向后兼容的结构化报告只读 API；保留全站侧栏的“档案栏 + 刊物正文”报告界面；
日报、周报、月报使用同一组件但呈现不同周期语义；桌面与移动端可用。
**边界**：不得复制 AIHOT 品牌、Logo、完整文案或像素布局；不得新增浏览器写凭据；
本卡不实现人工发布、下架或编辑，DRAFT 必须明确显示；不新增数据库表或迁移。
**完成标准**：详情返回真实 `report_item`、来源、Story、章节、统计与前后期导航；三周期
页面可访问；Python 报告测试、Java 测试、Web typecheck/lint/unit/build、Docker smoke 和
Chrome 桌面/窄屏验收通过。

### TASK-M5-003｜非阻塞报告发布状态机与审核 API

**状态**：✅ 2026-08-11 完成；决策见 ADR-0025，验收见
`docs/status/evidence/report-publication-20260811.md`。
**读取**：`01-product-requirements.md`、`05-api-contract.md`、
`07-quality-security-ops.md`、`11-end-to-end-runbook.md`、ADR-0019、ADR-0025。
**输入**：持续生成的 daily/weekly/monthly DRAFT、现有 OPERATOR Bearer 鉴权与
`admin_audit`、手工 `send-report`。
**产出**：确定性自动发布门禁、PUBLISHED 公共读取、受保护的报告发布/下架与预览 API、
持久化幂等键、正式邮件状态保护及历史 DRAFT 安全回填。
**边界**：报告状态不得参与内容入库、精选、Story 或 RAG；不得在浏览器或 Web 容器加入
OPERATOR 凭据；本卡不实现订阅、自动邮件调度或管理写 UI。
**完成标准**：合格报告可自动发布，不合格报告进入 REVIEW_REQUIRED，WITHDRAWN 不被
pipeline 自动解除；正式邮件拒绝非 PUBLISHED、dry-run 可预览；管理变更满足 RBAC、
二次确认、幂等和审计；历史报告不丢失；Python/Java/Flyway/Compose smoke 通过。

### TASK-M5-004｜报告订阅与定时投递闭环

**状态**：✅ 2026-08-11 完成；与 TASK-M5-003 分卡实现并独立提交验收。
**读取**：`01-product-requirements.md`、`05-api-contract.md`、
`07-quality-security-ops.md`、`11-end-to-end-runbook.md`、ADR-0025。
**输入**：只允许投递 PUBLISHED 的 `send-report`、现有 `delivery_log` 与报告周期状态。
**产出**：明确收件人/订阅事实模型、daily/weekly/monthly 定时投递、失败重试与可观测状态。
**边界**：在收件人来源、退订语义和时区策略得到确认前不得默认群发；不得把
`outbox_event` 描述成已有消费者；投递失败不得反向阻塞采集、精选或站内报告发布。
**完成标准**：同一期同一收件人至多一次正式投递；只发送 PUBLISHED；失败可重试、可审计、
可人工 dry-run；无订阅者时安全空跑；Compose 运行态与邮件沙箱验收通过。
**当前证据**：ADR-0026、Flyway V023、`docs/status/evidence/report-subscriptions-20260811.md`。
Core API 持有双重确认、订阅与投递事实，Web 只做代理和交互；本地 Mailpit 已实测申请、确认、
PUBLISHED 投递、在线阅读链接与退订，验收数据随后清理。

### TASK-M5-005｜生产部署预检与恢复门禁

**状态**：✅ 2026-08-11 完成；所有不依赖目标服务器的上线准备与本地真实恢复演练通过。
**读取**：`02-system-architecture.md`、`07-quality-security-ops.md`、
`11-end-to-end-runbook.md`、`docs/archive/m5-deployment.md`、
`docs/archive/m5-first-deploy-checklist.md`。
**输入**：现有 production Compose、Caddy、GHCR release workflow、备份 worker、当前本地
Compose 与已通过的 M4/M5 质量门禁。
**产出**：可执行的生产环境预检、不可变镜像与密钥占位检查、正确的 Cloudflare 客户端 IP
信任链、同提交发布测试门、内部端口不暴露、备份完整性检查、隔离恢复演练和公网 smoke。
**边界**：不创建或轮换真实供应商密钥，不修改 DNS/Cloudflare/服务器防火墙，不 push、
打 tag 或部署；这些动作必须在主人提供目标机与相应权限后执行。TASK-M5-004 作为独立 P1
后来已由 Core API 完成，没有把订阅功能塞进 ai-service 违反服务边界。
**完成标准**：生产 Compose 使用脱敏 fixture 可完整解析；危险默认值会被预检拒绝；release
只有同提交全量门禁通过后才构建推送；本地真实数据库完成 dump/restore 数据核对；本地核心
服务与关键页面保持健康；文档明确目标服务器到位后仅剩的外部执行步骤。

### TASK-M5-006｜首次生产部署与外部闭环

**状态**：✅ 2026-08-12 完成；首次生产闭环见
`docs/status/evidence/production-deployment-20260811.md`，当前交接见
`docs/archive/handoff-20260814.md`。
**读取**：`02-system-architecture.md`、`07-quality-security-ops.md`、
`11-end-to-end-runbook.md`、`docs/archive/m5-deployment.md`、
`docs/archive/m5-first-deploy-checklist.md`、TASK-M5-005 验收记录。
**输入**：主人待提供的新域名、香港 2C4G 目标服务器、公网部署脚本、不可变镜像发布门和
本地恢复证据。旧 `kuritian.online` 不续费，不再作为本卡上线域名。
**产出**：专用 SSH 密钥与非 root 运维边界、目标机系统审计、Docker/防火墙、生产配置、
DNS/Caddy TLS、按提交 SHA 的首次部署、公网 smoke、真实告警、异机备份和恢复复演。
**边界**：聊天中出现的口令视为泄露，不在命令、文件或日志中复述/使用；真实密钥不得进入
Git；出租方账号下的服务器按半可信主机处理，模型密钥必须专用且低额度；删除、覆盖数据库、
关闭 SSH 或变更域名所有权前必须有明确且可恢复的目标；已完成的 TASK-M5-004 不改变这些
生产安全边界。
**完成标准**：域名续费与 A 记录生效；80/443 只到 Caddy，内部端口公网不可达；HTTPS
证书与安全头通过；核心服务健康；AI 动态、精选、三周期报告与 RAG 公网可用；
告警失败/恢复均实收；异机备份存在且隔离恢复成功；部署提交、RPO/RTO 和回滚命令有记录。
**当前证据**：首次上线由 `v0.1.4@6e192a7` 关闭；导航维护版本 `v0.1.5@d58e639` 的
GitHub Release、服务器 checkout、`IMAGE_TAG` 与三张业务
镜像一致；10 个生产容器运行，核心健康检查通过。`aihotradar.online` 的 Caddy HTTPS、
公网 smoke、真实 RAG 引用、Gmail SMTP 实投、故障/恢复告警、校验和异机备份与 V024
隔离恢复均通过。首次生产目标已经关闭，后续升级按独立维护任务走 PR/Release/SHA 部署。

### TASK-M5-007｜DeepSeek 生成模型可见、可切换、可审计

**状态**：✅ 2026-08-11 完成；验收见
`docs/status/evidence/generation-model-selection-20260811.md`。
**读取**：`01-product-requirements.md`、`05-api-contract.md`、
`06-frontend-spec.md`、`07-quality-security-ops.md`、ADR-0027。
**输入**：现有 DeepSeek OpenAI-compatible 客户端、`llm_usage`、Core Admin RBAC/审计与
工程页面；硅基流动 embedding/reranker 保持现状。
**产出**：受控模型目录、PostgreSQL 当前配置与版本、受保护的读取/切换 API、模型配置页，
以及按实际模型配置快照记录的生成用量。
**边界**：只开放 `deepseek-v4-flash` / `deepseek-v4-pro`；不保存或显示 API key；不开放
任意模型字符串；不切换 embedding/reranker；不自动重算历史内容或历史向量；thinking 默认
显式关闭，未经专项回归不开放。
**完成标准**：OPERATOR 切换满足二次确认、幂等和审计；新生成调用采用新配置版本，历史
调用保留原模型与价目快照；VIEWER 只能读取；Java/Python/Web/Flyway/Compose 回归通过。

### TASK-M5-008｜RAG 质量与运行页面产品化收口

**状态**：✅ 2026-08-11 完成；验收见
`docs/status/evidence/rag-operations-ui-20260811.md`。
**读取**：`04-rag-agent-design.md`、`06-frontend-spec.md`、
`07-quality-security-ops.md`、TASK-M4-002、ADR-0021、ADR-0027。
**输入**：既有 90 题检索/生成评测快照、线上 `rag_query` / `llm_usage` 聚合、
模型配置与不可变价目快照。
**产出**：在不删除原始实验记录、不改变原页面视觉语言的前提下，把 `/eval` 改为先给出
发布门禁与剩余风险的 RAG 质量页，把 `/ops` 改为先给出 SLO、成本口径、瓶颈和建议动作的
运行页；历史价目缺失必须明确标为 legacy fallback，不能冒充实际账单。
**边界**：不修改检索策略、黄金集或评测结果；不新增基础设施；不把自动引用精度当作人工
正确性；不把供应商价目估算写成真实扣费；底层逐轮记录与阶段明细必须仍可查看。
**完成标准**：页面首屏能回答“是否达标、哪里有风险、下一步做什么”；价目来源可逐行追溯；
Web 类型、Lint、测试、构建与 Docker 运行态通过，Chrome 视觉验收若受工具故障阻塞必须如实记录。

### TASK-M5-009｜生产精选时间语义与邮件订阅体验收口

**状态**：✅ 2026-08-12 完成并随 `v0.1.6@6f03e75` 上线。
**读取**：`03-data-ingestion.md`、`06-frontend-spec.md`、`09-source-registry-fulltext.md`、
`10-source-adapter-implementation.md`、TASK-M5-004。
**输入**：生产首页当天 12 条精选均来自 arXiv 且显示 12:00 的实测、现有双重确认邮件订阅、
生产 SMTP 与定时投递服务。
**产出**：按 `Asia/Shanghai` 计算精选日；为同一来源族和研究内容设置可解释的日配额；
日期/批次精度来源不伪装成精确分钟；订阅弹窗明确确认、发送内容、发送时机和退订语义，
并完成受控邮箱的生产确认与一期报告投递验收。
**边界**：不修改信源原始 `published_at`，不凭抓取时间伪造论文发布时间；不发送逐条动态；
不绕过 PUBLISHED 门禁；不新增邮件旁路、消息队列或用户账号体系。
**完成标准**：当天非 arXiv 候选可进入当天精选，arXiv 不再占满整日；精确时间来源仍显示
时分、arXiv 显示批次语义；邮件 UI 在提交前后均能回答“会收到什么/何时收到”；Python、
Java、Web、Compose 与公网桌面/移动端验收通过，发布后数据库和页面证据写入状态文档。
**当前证据**：`docs/status/evidence/v016-selection-email-20260812.md`；生产当天 12 条精选已分布到
8 个来源族，arXiv 仅 2 条；1 个日报订阅已显式确认，下一期开始投递。

### TASK-M5-010｜工程数据时效语义与作品集封版

**状态**：✅ 2026-08-12 完成；代码、脱敏截图与面试材料已通过本地门禁，等待发布验收。
**读取**：`06-frontend-spec.md`、`07-quality-security-ops.md`、TASK-M5-008、
TASK-M5-009、`docs/archive/handoff-20260814.md`。
**输入**：现有 `/eval` 版本化评测摘要、动态信源健康数据、生产页面与发布证据。
**产出**：明确区分静态发布评测与动态运行状态；为信源后台提供可理解的刷新时间语义；
用脱敏生产截图、分层 README 与面试学习材料完成公开作品集封版。
**边界**：不改变 RAG 策略、评测结果、信源状态机或服务边界；不把历史实验写成实时监控；
不为了简历引入新中间件；公开截图不得包含邮箱、令牌、密钥或浏览器隐私信息。
**完成标准**：`/eval` 首屏能说明快照日期、模型/语料变化后的重评流程与实时运行入口；
信源后台能说明数据读取与页面刷新语义；README 30 秒内可理解项目价值与架构；面试材料覆盖
业务、采集、数据、RAG、后端、前端、部署、安全、权衡与追问；Web typecheck/lint/unit/build、
Docker 页面 smoke 与 Chrome 桌面/移动端视觉验收通过。
**当前证据**：`docs/status/evidence/portfolio-closeout-20260812.md`、`docs/interview/README.md`、
`docs/assets/screenshots/`；Web 73/73、typecheck、lint、production build 与 Docker HTTP smoke 通过。

### TASK-M5-011｜作品集叙事补全与腾讯云迁移基线

**状态**：✅ 2026-08-12 完成；纯文档与迁移基线经 PR #12 / GitHub CI 验证。
**读取**：`00-master-spec.md`、`02-system-architecture.md`、`03-data-ingestion.md`、
`04-rag-agent-design.md`、`06-frontend-spec.md`、`07-quality-security-ops.md`、
`11-end-to-end-runbook.md`、TASK-M5-010 与 `docs/archive/handoff-20260814.md`。
**输入**：已上线的 M0–M5 产品、五张脱敏截图、固定 RAG 发布评测、生产运行证据，
以及待购买的广州 2C4G5M / 60GB Ubuntu 24.04 Docker 轻量应用服务器。
**产出**：把根 README 重排为 30 秒、3 分钟、30 分钟三层阅读入口；按业务架构、采集与
数据模型、RAG、后端一致性、前端、部署安全、题库、简历 STAR、白板与演示拆成
`docs/interview/00`–`10` 十一份独立材料；记录新服务器兼容性、备案前平行迁移、DNS 回切
与容量边界。
**边界**：不修改 RAG 策略、服务边界、数据库、API 或生产运行提交；不把静态评测写成
实时监控；不把动态生产计数写成无日期的长期承诺；不在截图、README 或迁移文档中记录
邮箱、令牌、口令与服务器管理凭据；本卡不代替主人购买实例或提交 ICP 备案。
**完成标准**：README 能分别支持 30 秒扫读、3 分钟架构理解与 30 分钟技术深挖；11 份
面试材料各自回答一个稳定主题且没有并行重复版本；所有相对链接、图片、敏感串扫描与
仓库文档门禁通过；分支经 PR/CI 合入 `main`，并明确本次纯文档变更不触发生产部署。
**当前证据**：`docs/status/evidence/portfolio-interview-completion-20260812.md`、
`docs/status/evidence/tencent-cloud-migration-readiness-20260812.md`、`docs/interview/README.md`。

### TASK-M5-012｜Docker 磁盘增长边界

**状态**：✅ 2026-08-12 完成；本卡只约束本地与生产 Docker 存储增长，不改变业务行为。
**读取**：`07-quality-security-ops.md`、TASK-M5-005、TASK-M5-011 与当前 Compose。
**输入**：本地 Docker Desktop 曾累计 45.02GB 镜像、24.74GB BuildKit 缓存和 7.66GB 卷；
运行容器可写层不足 1MB，确认增长来自历史构建产物而非业务数据库。
**产出**：所有 Compose 服务使用压缩轮转的 `local` 日志驱动，每容器最多 3 个 10MB 日志；
Windows 维护脚本把 BuildKit 缓存限制在 5GB，并删除七天以上且未被容器引用的镜像；计划任务
每日执行，明确永不自动 prune volume。
**边界**：不删除 PostgreSQL/Redis 挂载卷，不停止当前生产，不让生产主机本地构建业务镜像；
宿主 VHDX 收缩仍是需要停 Docker Desktop 的独立维护窗口。
**完成标准**：本地/生产 Compose 可渲染；生产所有服务具有相同的有界日志配置；维护脚本在
Docker 运行和未运行时均安全；重建本地容器后实际日志驱动为 `local`；PostgreSQL/Redis 及
项目健康检查通过。
**当前证据**：`docs/status/evidence/docker-storage-controls-20260812.md`。

### TASK-M5-013｜仓库卫生、证据归档与代码学习地图

**状态**：✅ 2026-08-12 完成；只整理可再生产物和知识入口，不改变业务行为。
**读取**：`00-master-spec.md`、`07-quality-security-ops.md`、`12-delivery-index.md`、
TASK-M5-011、TASK-M5-012 与当前全部受 Git 管理文件。
**输入**：482 个受 Git 管理文件、83 份 `docs/status/` 文件、两个历史工具 worktree、
本地构建缓存、工作区恢复备份及已验证的 Windows 异机备份任务。
**产出**：清理明确可再生的缓存和已合并 worktree；保留未提交用户改动为可恢复 stash；
工作区备份仅在同名、同大小、同 SHA-256 异机副本存在后删除；补齐代码全景图、状态证据索引、
仓库卫生验收和文档导航；防止临时挂载目录再次进入工作区。
**边界**：不执行 `git clean -xdf`，不删除 `.env`、依赖目录、PostgreSQL/Redis 卷、黄金集、
评测 JSON 或唯一备份；不移动已有证据文件，不修改服务边界、RAG 策略、数据库/API 和生产机；
不把历史快照改写成当前状态。
**完成标准**：所有源码、迁移、配置、基础设施和文档都有可追踪入口；Git 跟踪文件无临时名、
重复内容或敏感串；Markdown 相对链接、规格、Python、Java、Web、Compose 与 Flyway 门禁通过；
整理 PR 经 CI 合入 `main`，生产版本差异被明确记录。
**当前证据**：`docs/status/evidence/repository-hygiene-20260812.md`、`docs/code-map.md` 与
`docs/status/README.md`；PR #14 的最终 GitHub Actions run `31610709745` 已在干净的
JDK 21/Node/Python/PostgreSQL 环境通过 Spec、AI service、Core API、Web 与 Flyway 五组门禁。

### TASK-M5-014｜实现事实校准、工程手册与面试教材重构

**状态**：✅ 2026-08-13 完成；只校准实现事实、重构知识入口并增加文档门禁，不改变运行行为。
**读取**：`00-master-spec.md`、`02-system-architecture.md`、`03-data-ingestion.md`、
`04-rag-agent-design.md`、`10-source-adapter-implementation.md`、`11-end-to-end-runbook.md`、
全部 ADR、核心代码入口与现有 `docs/interview/`。
**输入**：当前代码/Compose/Flyway 实现、M0–M5 历史证据，以及现有面试材料过度压缩、
Outbox/调度/证据物理表表述漂移的审计结果。
**产出**：先以 ADR-0028/0029 固定当前任务编排和证据物理模型，再建立按业务链路、运行
架构、数据状态、采集、内容、报告邮件、RAG、三端实现、部署运维和工程权衡组织的工程手册；
面试材料扩展为分层口述、代码走读、100+ 题库、STAR、白板、演示和学习计划；建立文档
分级、历史冻结和自动链接/事实校验。
**边界**：不改变业务代码、数据库、API、RAG 策略或生产运行版本；不删除历史负结果；
不把目标架构、预留表、动态生产计数或历史评测写成当前实时事实。
**完成标准**：规格与当前实现不再冲突；工程手册可独立完成全链路学习；面试材料支持
30 秒到 30 分钟分层表达及代码证据追问；Markdown 链接、规格、敏感串与相关代码测试通过；
PR/CI 合入 `main`，纯文档变更不触发生产部署。

### TASK-M3-REOPEN-001｜Story 公开入口有效性收口

**状态**：✅ 2026-08-13 完成；验收记录见
`docs/status/evidence/story-public-experience-20260813.md`。本卡只收口公开阅读体验，不重写聚类身份或算法。
**读取**：`00-master-spec.md`、`01-product-requirements.md`、`03-data-ingestion.md`、
`06-frontend-spec.md`、M3 里程碑与 `docs/handbook/06-content-story-selection.md`。
**输入**：本地 1693 个 Story 中只有 39 个达到至少两家独立信源；现有列表仍将 Story 表达为
另一份资讯流，详情暴露内部相似度，却没有直接显示参与来源与阅读目的。
**产出**：公开入口改为“事件追踪”，只展示至少两家独立信源且最低聚类置信度不低于
`0.67` 的事件；列表读模型返回参与来源名称，卡片直接说明来源构成；详情以主来源摘要和
来源时间线组织阅读，不再向普通读者展示内部聚类相似度；同步 OpenAPI、测试和验收证据。
**边界**：不删除 `story`/`story_item`，不改变精选、报告或 RAG 的 Story 折叠；不在本卡修改
聚类合并阈值、全量重建策略、Story 稳定身份、组织母体归一化或 486 条待复核建议；公开读取
可使用更严格的置信度门槛；不把多方报道表述为事实已经得到独立证实。
**完成标准**：公共列表查询始终只返回 `independent_source_count >= 2` 且最低置信度达到
`0.67` 的事件；列表和详情均可看到具体来源；详情不显示算法相似度；Java、Web、Python
Story/报告/RAG 回归、生产构建与 Docker 页面冒烟通过。

### TASK-M5-015｜主题地图关联质量与可解释导航

**状态**：✅ 2026-08-13 实现与克隆语料验收完成；只修正主题/厂商导航语义，未改变 RAG 检索策略。
**读取**：`00-master-spec.md`、`01-product-requirements.md`、`03-data-ingestion.md`、
`06-frontend-spec.md`、ADR-0030 与 `config/taxonomy.yaml`。
**输入**：厂商页把 `subject/object/mention` 等价收录、详情 40 条被误写为总数、主题关联无
公共展示门槛、重新加工不移除旧关联；2026-08-13 本地 OpenAI 关联样本中仅 39.9% 为主体，
45.0% 为顺带提及。
**产出**：以版本化 `item_vendor_relation` 保存核心/相关/提及关系和原因；成功加工时原子替换
实体与主题关联；增加厂商游标 feed、真实计数、近七日计数和匹配解释；公共主题只使用置信度
达标且每篇前三的关联；前端保持现有信息密度并增加关系分层和更新时间。
**边界**：不删除 `item_entity` 弱提及事实，不新增 LLM 调用、搜索引擎、消息中间件或图数据库；
不改变 RAG、Story、精选和报告策略；旧厂商数组 API 在弃用周期内保留。
**完成标准**：历史和新增内容使用同一关系规则；厂商默认页不再混入纯 mention；卡片与详情
总数一致且支持分页；每条内容可解释命中原因；Python、Java、Web、Flyway、Compose 与页面
视觉回归通过，并保存主题地图质量基线与剩余召回风险。

### TASK-M5-016｜主题地图关系黄金集与回归门禁

**状态**：🟡 2026-08-13 工程阶段完成；真实快照抽样、双人盲审、独立裁决、脱敏归档与严格
校验工具已通过，1995 条候选等待真实人工复核，不能把待复核状态写成分类质量已达标。
**读取**：`00-master-spec.md`、`01-product-requirements.md`、`03-data-ingestion.md`、
`06-frontend-spec.md`、ADR-0030、TASK-M5-015 与 `data/golden/topic-map/README.md`。
**输入**：V025 已让厂商关系和公共主题投影可解释，但当前规则仍由阈值与启发式产生；没有独立
人工标签时，只能证明关系可重放，不能证明 403 条 OpenAI 内容或 73 条 RAG 内容真的相关。
**产出**：按每个厂商的 `primary/related/mention/unmatched` 和每个主题的
`public/suppressed/unmatched` 确定性抽样；候选绑定原始正文 revision/hash；校验完整分层、
样本不足、重复关系与审核元数据；全部人工复核前拒绝输出效果指标；复核后按分层总体规模计算
厂商核心精度、公开关系 precision/recall 与主题 precision/recall。
**边界**：第一阶段不改 V025 分类器、不调用 LLM 自动标注、不把第三方正文候选队列提交到公开
仓库、不预设看过结果才决定的数值门槛；第二阶段由人工完成标签和争议复核，再预注册 v2 目标。
**完成标准**：`topic-quality sample` 在同一 MVCC 快照生成稳定候选；`validate` 能识别空分层、
样本量、重复、revision 与审核元数据错误；存在待审核样本时 `evaluate` 非零退出且不输出部分
准确率；双人盲审不得暴露生产预测，分歧必须由独立第三人裁决；人工集完成后保存脱敏标签、
加权基线与分层 bootstrap 95% 置信区间，再决定是否进入关系分类器 v2。

**作品集收口**：⏸ 2026-08-13 明确省略真实双人盲审与第三人裁决。工程抽样、隐藏预测、
revision/hash 绑定、严格校验和评估工具保留，但不输出人工 precision/recall，也不把 1,995 条
待审核候选写成准确率。团队化执行流程与面试边界见 `docs/interview/03-rag-deep-dive.md`。

### TASK-M5-017｜主题时间线正确性、感知性能与 RAG 语料实证收口

**状态**：✅ 2026-08-13 完成。PR #17/版本 v0.1.9 已发布；生产厂商 feed 日期单调倒序，
主题页热缓存 TTFB 约 0.20–0.35 秒，Chrome 导航/忙碌反馈门通过；原文语料门随 TASK-M5-018
在 v0.1.10 完成最终验收。
**读取**：TASK-M5-015/016、`06-frontend-spec.md`、`04-rag-agent-design.md`、ADR-0029/0030、
厂商 feed、Web 时间线、chunker/backfill 与生产只读快照。
**输入**：厂商相关页按 relation score 优先导致 5/8 月日期交错；全屏加载 portal 放大约 0.2 秒
导航等待；2,098 篇当前非空正文中 2,095 篇已切，7,912 个当前块全部向量化，但 14 个旧块因
无换行超长正文超过 1,200-token 硬上限。
**产出**：厂商 cursor 时间优先；Web 时间倒序不变量；metadata/page 请求去重；保留旧页面的
轻量 pending 导航；单行超长安全切分与 `rechunk --oversized-only`；生产原文切块/向量审计；
把人工复核未执行的边界和 RAG 原文证据写入面试材料。
**边界**：不改 V025 关系分类规则，不改 RAG 检索策略/模型/核心实体，不引入新缓存或基础设施，
不伪造人工标签；只重切超过当前硬上限的 current revision，随后幂等补其向量。
**完成标准**：厂商 feed 日期单调倒序且 cursor 不重不漏；Web 打乱输入仍按时间展示；当前
revision 无 >1200 token chunk、全部非空正文有块、全部 current chunk 有 bge-m3 向量；Java、
Python、Web、CI、生产 smoke 与浏览器视觉回归通过。
**证据**：`docs/status/evidence/topic-timeline-performance-20260813.md`、
`docs/status/evidence/rag-corpus-audit-20260813.md`。

### TASK-M5-018｜引用安全的不可变分块集

**状态**：✅ 2026-08-13 完成。PR #18/版本 v0.1.10 已发布到生产；V026、定向重切、增量
Embedding、SQL/HTTP/Chrome、备份恢复演练全部通过。该卡由 TASK-M5-017 的生产重切外键
保护现场触发。
**读取**：`04-rag-agent-design.md`、ADR-0016/0029/0031、TASK-M5-017、V001/V026、
chunker/backfill/retrieval/parent 与 citation 查询。
**输入**：旧 `chunk_revision` 先删除同 revision 的块；生产中已有块被 `rag_citation` 引用，外键
拒绝删除并使事务安全回滚。删除引用或原地覆盖都会破坏历史答案的可复核性。
**产出**：Flyway 为 chunk 增加不可变 `chunk_set_id` 和唯一 active set；重切退役旧 set 后插入
新 set；检索、Embedding、评测和当前语料指标仅读 active；历史引用继续读 retired；parent 仅在
同 set 展开；补充生产故障、生命周期与人审边界的面试材料。
**边界**：不改正文 revision、不级联删除 citation、不切换 embedding/reranker/生成模型、不改变
召回融合策略；本卡不物理清理 retired evidence。
**完成标准**：V026 空库和升级迁移通过；已引用块可安全重切；active revision/ordinal 唯一；
所有在线召回和向量回填排除 retired；历史引用与父块仍可解析；TASK-M5-017 的 14 个超限 active
块归零并补齐向量；CI、发布、生产 SQL/HTTP/浏览器验收通过。

**生产证据**：13 个受影响 revision 从 80 个旧 active 块生成 107 个新 active 块；107/107 使用
`BAAI/bge-m3` 增量向量化且 remaining=0；当前超限块、缺向量、active 序号重复、chunk 等于
`summary_zh` 均为 0；3 个 retired chunk 仍被历史引用并可解析。迁移后备份 132MB，隔离恢复
快照为 `140|2215|9121|1788|17|026`。一个 18 字符且仍为 `DISCOVERED` 的包版本事件尚未进入
正文处理阶段，不计为 RAG 漏切。

### TASK-M5-019｜业务深挖教材、工作区清洁与分层容量基线

**状态**：✅ 2026-08-14 完成；本卡只补可复现的工程证据和学习材料，未改变业务架构、
RAG 检索策略或生产容量。
**读取**：`00-master-spec.md`、`02-system-architecture.md`、`03-data-ingestion.md`、
`04-rag-agent-design.md`、`07-quality-security-ops.md`、TASK-M5-014/017/018、全部当前 handbook、
interview、Prompt、评分、缓存和服务入口代码。
**输入**：当前 README 版本/迁移/动态数字已经落后于 v0.1.11/V026；业务教材尚未集中解释
LLM 调用、Prompt、推荐排序、阈值、Agent/记忆边界和失败案例；本地存在测试、类型检查与构建
产生的可再生缓存；项目缺少隔离第三方模型成本的分层压测脚本和诚实容量口径。
**产出**：校准 README 当前事实；按采集、内容加工/推荐、报告邮件、RAG 离线/在线、评测与
交付六条主线扩写 handbook/interview；新增 LLM/Prompt/阈值与 Agent 编排专题；提供默认 dry-run
的跨平台缓存清理工具；使用本地 Docker Compose 与 k6 建立 Web/Core API/AI 本地检索、缓存
冷热和受控外部模型路径的分层负载模型，保存环境、命令、延迟、吞吐、资源和限制。
**边界**：不压测公共生产域名，不在并发测试中消耗真实 LLM/Embedding 额度；不删除 `.env`、
`.venv`、`node_modules`、数据库卷、黄金集、fixture、评测证据或唯一备份；不为了简历引入
LangChain/LangGraph、Kafka、Elasticsearch、Kubernetes 或新运行时中间件；框架比较只记录
当前选择、触发条件和迁移代价。
**完成标准**：缓存清理只命中 allowlist 且二次运行幂等；负载脚本可在干净开发机复现，至少
覆盖 Core API 读路径、Web SSR/代理、AI 本地 RAG 统计/数据库控制路径；报告同时
给出吞吐、p50/p95/p99、错误率、容器 CPU/内存、数据库/Redis/线程池观察和冷热语义，不能把
本地开发机结果包装成 2C4G 生产 SLA；文档代码路径、阈值、Prompt 和实现状态经自动校验，
Python/Java/Web/Compose 相关门禁通过。

### TASK-M5-020｜RAG 统计聚合性能与 2C4G 容量验收

**状态**：✅ 2026-08-14 修复、CI、香港 2C4G 低风险生产验证完成；隔离同规格寻顶/soak 作为容量规划后续项。
**输入**：TASK-M5-019 的真实 `/rag/stats` 基线在 20 VU 下 p95 918.94 ms，越过 750 ms 初始门；
当前开发机结果不能外推生产容量。
**目标**：profile `retrieval_summary` 聚合 SQL 与序列化，先以查询/索引或短 TTL 可失效缓存降低
统计页长尾；在脱敏生产副本、相同镜像 SHA 和 2C4G 限额上完成冷/热阶梯、恒定到达率与 soak，
形成满足 SLO 的最高稳定容量和 30% 余量。
**边界**：不压公共生产域名，不调用真实 LLM/Embedding/reranker 做并发压测，不用调大门限掩盖
失败，不因单机基线提前引入 Kafka/Kubernetes/独立向量库。
**实现记录（2026-08-14）**：SQL 单独压测约 1,080 TPS/9.26 ms，确认根因是 async route 内同步
psycopg 与并发重复聚合；改为 `asyncio.to_thread`、按窗口进程内 single-flight、Redis 30 秒可失效
快照。相同本地 20 VU 复测 AI P95/P99 从 837.99/4046.49 ms 降至 11.21/18.77 ms，整轮
15,536 请求、154.91 req/s、0 错误。生产脚本只跑 1→2→5 VU、只读内部路径、pgbench 和 Redis
观察；真正容量结论仍必须等隔离 2C4G 阶梯与 soak。

**生产证据（2026-08-14）**：同 SHA 的 10 个容器健康，1→2→5 VU 内部混合读完成 1536 请求、
25.09 req/s、0 错误；AI/Core/Web P95 分别为 10.69/96.82/644.09 ms。pgbench 内容流/RAG
统计为 741.02/79.43 TPS 且 0 失败；Redis PING 为 40.4k–45.4k req/s、0 eviction。该轮是
低风险发布验证，不是容量寻顶，详见 `docs/status/evidence/loadtest-m5-020-production-20260814.md`。

### TASK-M5-021｜后端域内分层、运行参数与作品集说明收口

**状态**：✅ 2026-08-14 已由 PR #22 合并并发布 `v0.1.14@2ba1222`；公开 API、数据库和
RAG 策略未变。
**读取**：`00-master-spec.md`、`02-system-architecture.md`、TASK-M5-019/020、Core API 与 AI
Service 全部入口、当前生产 Compose/JVM 只读事实。
**输入**：Core API 虽按 `content/subscription/admin` 分域，但 Story/Report/Source Controller 中仍有
直接 JDBC 或查询/聚合职责，仓库浏览时难以看清 transport/application/persistence 边界；Python
虽已按 ingestion/processing/rag 分域，缺少自动门禁防止 FastAPI 渗入领域层；README 的生产版本、
测试数和 JVM 说明落后，Compose 注释错误地把 512 MiB 的 75% 描述为 480 MB heap。
**产出**：Story/Report 拆出 Service 与 Repository，Source SQL 收口 Repository；ArchUnit 禁止
Controller 直接依赖 JDBC；Python AST 测试约束 FastAPI 与领域依赖方向；两端模块 README、工程
手册、面试专项、代码地图和根 README 说明 package-by-feature/域内分层、JDBC 非 JPA 取舍、实际
JVM/容器预算、Redis 缓存/限流语义与腾讯云备案迁移边界。
**边界**：不改数据库、公开 API、服务边界、RAG 检索、邮件状态机或 Redis 事实语义；不为了目录
外观引入 JPA、LangChain/LangGraph 或全局四层包；腾讯云广州机不写成当前生产环境。
**完成标准**：Java 21 全量 test/verify、Python pytest/mypy/ruff/format、文档链接和生产 Compose
静态门禁通过；Controller→JDBC 与 FastAPI 领域渗透的回归测试可复现；动态 JVM 数字标注日期。
**发布证据**：主分支 CI 与 tag Release 全绿，GHCR 三镜像均由同一 40 位 SHA 构建；香港
`production`、`IMAGE_TAG` 与三镜像已对齐 `2ba12225e25e9ed7efe7e116928293b0d535f2a7`，10 个
容器健康，公开 smoke 通过。部署后生成并校验 143 MiB 备份，隔离恢复得到
`140|2358|9735|1919|17|026`（source/content/chunk/story/report/Flyway），恢复库按守卫规则清理。

### TASK-M5-022｜作品集仓库入口与 README 信息架构收口

**状态**：✅ 2026-08-14 完成；仅整理仓库入口与作品集说明，不改变运行行为。
**读取**：`00-master-spec.md`、`02-system-architecture.md`、TASK-M5-019/021、根目录规则入口与
README 当前首屏。
**输入**：根目录同时跟踪 `AGENTS.md`、`CLAUDE.md` 与 Cursor 规则指针，内容虽以转发为主，
仍增加首次浏览噪声和规则再次漂移的可能；README 的业务、服务和 RAG Mermaid 图横向分支过多，
GitHub 预览需要缩放后才能理解，缺少一张解释根目录为何存在的阅读地图。
**产出**：以工具无关的 `AGENTS.md` 作为唯一工程规则入口，移除 Claude/Cursor 重复指针；保留并
解释 Flyway migrations、契约、配置、CI 与交付目录；把 README 的业务链路、运行拓扑和 RAG
链路改为无需缩放的分层文本图，补充面试官 30 秒/3 分钟/深入阅读路径与根目录地图。
**边界**：不删除 migrations、fixtures、黄金集、规格、ADR、CI 或部署资产；不改数据库、API、
服务边界、RAG 策略和生产镜像；历史状态文档不重写，只修当前规范中的活动入口。
**完成标准**：README 不再依赖 Mermaid 才能理解三条主线；仓库根目录每个一级入口都有用途；
当前规范不再要求已删除的工具专用指针；文档/规格校验与 `git diff --check` 通过。
**验证证据**：`validate_spec.py`、`validate_docs.py`、Ruff 与 `git diff --check` 通过；README 中
业务、服务和 RAG 三条主线均为纯文本图，根目录不再跟踪 `CLAUDE.md` 或 Cursor rule，Flyway
V001–V026、契约、CI、部署与评测证据保持不变。

### TASK-M5-023｜README 证据优先分层与公开阅读体验

**状态**：✅ 2026-08-14 完成；只调整公开项目入口，不改变运行行为。
**读取**：`00-master-spec.md`、`01-product-requirements.md`、`02-system-architecture.md`、
TASK-M5-019/021/022、当前 README、handbook/interview/status 导航。
**输入**：README 首屏仍被生产数字占用，RAG 截图折叠过深；仓库地图标题直接写“面试官”，
暴露内部使用目的；工程亮点未从功能清单中独立出来；文档导航长表不利于分层阅读。
**产出**：首屏只保留定位、Live Demo、紧凑技术栈、首页与 RAG 两张主图；把带日期的生产和
评测数字折叠为非实时快照；按 30 秒、3 分钟、30 分钟按需、本地运行、验证、边界和分层文档
导航重写；仓库地图使用中性标题并解释代码、迁移、契约、配置、交付与证据目录的职责；新增
5–7 条决策型工程亮点。
**边界**：不编造用户量、指标和功能；不更新生产镜像或服务器；不改变 API、数据库、RAG、
邮件和服务边界；根 README 不复制 handbook/status 的全部实现细节。
**完成标准**：两张关键截图在首屏直接可见；所有数字都有日期、样本量或非实时说明；三条 text
架构图无需 Mermaid；导航分为必读、深入、项目讲解与面试准备；规格/文档/链接/Ruff 和
`git diff --check` 通过。
**证据**：README 首屏直接显示 `home.png` 与 `rag-answer.png`；仓库地图已改为中性的“代码与
证据如何组织”；`python scripts/validate_docs.py` 检查 136 份 Markdown / 322 个本地链接，
`python scripts/validate_spec.py`、`python -m ruff check scripts` 与 `git diff --check` 均通过。

### TASK-M5-024｜公开动态中文阅读就绪门禁

**状态**：✅ 2026-08-15 已由 PR #26 合并，随 `v0.1.15@709378c` 部署香港生产。
**读取**：`01-product-requirements.md`、`09-source-registry-fulltext.md`、
`10-source-adapter-implementation.md` 与当前采集/结构化流水线。
**输入**：采集每 120 秒入库、LLM 流水线每 900 秒结构化，两者之间的 `PENDING` 窗口被
`/items` 直接展示；`SKIPPED` 记录还会永久退回英文原题，GitHub/RSS excerpt 中的 HTML 与
Markdown 因而以文本形式露出。生产抽查确认同一批记录在后续 `ENRICHED` 后已有正确中文字段。
**产出**：公开 feed、日期导航与分类计数统一只读取 `ENRICHED` 且中文标题/摘要完整的记录；
入库总数与后台状态仍保留全部候选；Web 卡片增加第三方 HTML/Markdown 纯文本化的防御边界。
**边界**：不删除或改写原文/候选记录，不改变详情页的原始证据能力，不缩短处理间隔，不把
Redis 变成状态源；是否发布以本地回归与用户确认后的独立提交为准。
**完成标准**：SQL 门禁测试、Web 纯文本清洗测试、Java/Web 全量相关门禁与本地浏览器回归通过；
最新 `PENDING/SKIPPED` 不再出现在公开列表，完成结构化后自动进入列表。
**验证**：Java 21 容器 `mvn -B verify` 85/85；Web `typecheck`、`lint`、`test`（81/81）与
生产构建通过；本地 PostgreSQL 存在 196 条 `PENDING`、88 条 `SKIPPED`，临时挂载新 JAR 的
Core API 实测前 8 条全部为中文字段完整的 `ENRICHED`，未改动原始候选数据。

### TASK-M5-025｜证据入库、Redis 与 RAG 质量教材收口

**状态**：✅ 2026-08-15 已由 PR #26 合并并发布 `v0.1.15@709378c`；三份 handbook、
全量 CI、同 SHA 三镜像、生产 preflight、10 服务健康等待与公网 smoke 均通过。
**读取**：`03-data-ingestion.md`、`04-rag-agent-design.md`、`09-source-registry-fulltext.md`、
`10-source-adapter-implementation.md`、ADR-0005/0015/0029/0031，以及当前 ingestion、chunking、
RAG cache/eval、Java CacheConfig 和 Flyway 代码。
**输入**：现有教材分别介绍采集、RAG 与 Redis，但没有把不同 profile 的发现载荷、全文来源、
数据库行、实际切块形态、图片/PDF 边界、全部 Redis key/TTL，以及 90 题到 `/eval` 静态快照的
生成过程放在同一组可核验专题中；TASK-M5-023 的中文公共阅读门也尚未发布。
**产出**：不同信源到 `raw_document/item/revision/chunk/citation` 的字段与样例；400/120/700/
60/1200 切块规则、不可变 chunk set 与多模态边界；Java/Python Redis key、TTL、失效、限流和
PostgreSQL fallback；六类 90 题、schema、指标、B2/B8/GEN-FIX、质量页刷新与发布门；完成
TASK-M5-023 的提交、CI、不可变镜像和生产 smoke。
**边界**：不把本地 2026-08-15 动态样本写成生产承诺；不宣称图片 OCR/视觉 RAG、PDF 版面引用、
报告 Redis cache、outbox 消费者或实时 `/eval` 已实现；不改变 RAG 策略、核心实体或数据库。
**完成标准**：三份专题可从 README/handbook/interview 导航到达；命令、TTL、字段、样例和当前
边界与代码一致；文档校验、Python/Java/Web 全量门禁、GitHub CI/Release、香港生产部署与公网
内容/RAG/运行页 smoke 通过。

### TASK-M5-026｜信源后台环境快照与国内官方源扩展

**状态**：✅ 2026-08-17 已由 PR #32 合并，并随
`v0.1.18@02e2d83` 部署香港生产。
**读取**：`09-source-registry-fulltext.md`、`10-source-adapter-implementation.md`、
`config/ingestion-profiles.yaml`、当前 SourceRepository/API/Web 控制台与中文信源生产证据。
**输入**：本地与生产使用独立 PostgreSQL，历史采集状态和同步时间天然不同，但旧页面硬编码注册
总数且“刷新状态”没有环境、数据库更新时间和完成反馈，容易被误解为跨环境同步或立即采集；华为
社区占位源缺少稳定同站官方文章流，而美团技术团队提供稳定官方 RSS 与公开 dated article。
**产出**：数据库返回注册/启用/关闭数、配置版本与数据更新时间；Web 明示当前环境及刷新只重读
当前数据库；刷新按钮带进行中/完成反馈；美团官方 RSS 以 discovery-only fixture、文章全文 fixture、
路径/主机约束和全文门禁替换不可激活占位源；注册表版本从 YAML 自动写入 PostgreSQL。
**边界**：刷新不触发采集、不跨环境同步、不携带 OPERATOR 写凭据；RSS 导语不作正文；不绕过
robots/访问控制，不因“大厂”标签启用缺少稳定全文和回放证据的来源。
**完成标准**：注册表增量登记为 143 源，保留既有禁用源的稳定 ID 与历史关系；新增源发现与全文 fixture、Spec/Python/Java/Web 门禁通过；本地
Compose 同步后页面显示本地环境与数据库汇总；生产发布后受控采集最多 3 篇并记录全文/结构化/
切块/向量证据，失败则降级或回滚而不是保留伪 ACTIVE。
**生产证据**：发布工作流的 Web、Core API、AI Service 三张镜像与服务器 `main`、`IMAGE_TAG`
均对齐提交 `02e2d83`；部署前生成 183 MiB PostgreSQL 备份，catalog、SHA-256 与隔离恢复通过。
美团 3 篇、PaddlePaddle 1 篇、ModelScope 1 篇受控样本均通过全文门禁并进入 `ENRICHED`，分别
形成 8、25、1 个活跃 evidence chunk，34/34 已生成 bge-m3 向量。美团运行态已为 `ACTIVE`；
两个 GitHub Release 源仍处于无失败的 `PROBING` 观察期，不把“成功采到一篇”伪装成长期健康。
公网 `/admin/sources` 已显示当前环境、配置/数据库更新时间与动态统计；“刷新状态”只做 no-store
只读重取，不触发采集、不跨环境复制数据。

### TASK-M5-027｜文档事实源、生命周期与代码一致性重构

**状态**：✅ 2026-08-17 完成。当前事实入口、历史冻结标识、交付索引、ADR 导航、
handbook/interview 分层和代码事实校验均已收口；验收证据见
`docs/status/evidence/documentation-refresh-20260817.md`。
**读取**：根 `README.md`、`00-master-spec.md`、全部 `docs/`，以及 `apps/`、`database/migrations/`、
`config/`、`infra/`、`.github/workflows/` 和测试目录。
**输入**：当前代码与生产证据已经推进到 143 个登记信源、9 类 Profile、Flyway V026 和
`v0.1.18`，但当前状态、交付索引、部署设计、handbook 与 interview 中仍混有 140 个信源、
V024/V025、v0.1.5/v0.1.7/v0.1.15 及被取代交接等旧口径；现有链接校验不能发现反引号路径、
无日期动态数字和“当前目录引用旧生产版本”等语义漂移。
**产出**：建立唯一当前事实入口；冻结累计开发日志和历史交接；按当前代码校准 handbook；
让 interview 只派生表达而不复制动态事实；收口 roadmap/design/status 的生命周期；扩展文档门禁，
自动核对配置数量、最新迁移、当前入口、仓库路径和动态数字标签。
**边界**：不改写历史评测 JSON、负实验、既有 ADR 和日期化生产证据；不把 GitHub `main` 的
文档提交写成正在运行的生产镜像；不改变 API、数据库、RAG、采集、邮件或部署行为。
**完成标准**：当前状态只有一个入口；所有活文档与代码、迁移和配置一致；历史材料明确冻结；
handbook/interview 分层清楚；文档与规格校验、全量应用测试和 `git diff --check` 通过。
**验收说明**：文档/规格/ruff/diff 门禁通过；Python 935 项通过（2 skipped），Web 81 项与生产
构建通过，Java 21 容器内 86 项通过。Windows bind mount 上的 Maven `verify` 在测试全部通过后的
fat JAR 写入阶段长时间无输出并被人工中止，因此这里只声明 Java 测试通过，不声明该次容器命令
完成了完整 verify；CI 与镜像构建仍是可交付产物的正式门禁。

### TASK-M5-028｜文档发布与仓库核验

**状态**：✅ 2026-08-17 完成。
**读取**：`TASK-M5-027` 的变更与验收证据、`.github/workflows/ci.yml`、仓库分支和远端状态。
**输入**：完成但尚未提交的文档事实源重构。
**产出**：在独立 `codex/` 分支提交文档变更，完成敏感信息与临时产物检查，推送远端并以
GitHub CI 的 Web、Core API、AI Service、Flyway 与规格校验结果作为合并依据。
**边界**：不在 CI 通过前合并 `main`；不触发生产发布，不修改香港服务器的 `IMAGE_TAG`；
文档发布与业务镜像发布是两个独立动作。
**完成标准**：工作区只包含本任务预期文件；本地门禁通过；远端分支存在；CI 结论可追溯；
若 CI 失败则保留失败证据并先修复，不把分支存在写成已发布到 `main`。
**验收说明**：分支 `codex/documentation-current-facts`、PR #34；首个远端提交 `9052d57` 的
Spec validation、Flyway from empty database、Core API、AI service、Web 五项 GitHub CI 全部通过。
该任务只发布文档与门禁，不改变生产 `IMAGE_TAG`。

### TASK-M5-029｜GitHub Actions Node 24 运行时升级与兼容性验证

**状态**：✅ 2026-08-17 完成。验收证据见
`docs/status/evidence/ci-actions-node24-20260817.md`。
**读取**：`.github/workflows/ci.yml`、`.github/workflows/release.yml`、TASK-M5-027/028、
GitHub 官方 Action 发布说明与最近一次 `main` CI 告警。
**输入**：`main` CI 已由 GitHub 临时把旧 Action 强制切到 Node 24 运行，并明确提示
`actions/setup-java@v4` 等版本弃用；继续依赖兼容垫片会让未来 Runner 更新时突然失效。
**产出**：把 checkout、Python、Java、Node 的官方 Action 升级到当前稳定主版本；显式关闭
setup-node 新增的 npm 自动缓存，保持既有无缓存语义；通过 pull request 重跑规格、Python、Java、
Flyway 与 Web 五路门禁，并保存日期化交付证据。
**边界**：不改变 Node 22、Python 3.12、Java 21、Maven、npm 或业务依赖版本；不升级 Docker
构建 Action；不修改 API、数据、RAG、采集、邮件或生产 `IMAGE_TAG`，也不触发 tag release。
**完成标准**：工作流 YAML 可解析；本地文档/规格/diff 门禁通过；PR 五路 CI 全绿且不再出现
旧 Action 的 Node 20 弃用告警；合并 `main` 后 push CI 通过。
**验收说明**：PR #35 首轮 run `32025546259` 的 Spec validation、AI service、Core API、
Flyway from empty database 与 Web 五项全部通过；日志中没有旧 Action 的 Node 20/强制 Node 24
兼容告警。合并后的 `main` push CI 结果记录在交付证据中。

### TASK-M5-030｜模型配置补记录、前端字号体系与架构核查收口

**状态**：✅ 2026-08-19 完成。

**读取**：`architecture-review-20260818.md`、`apps/web/src/app/globals.css`、
`docs/status/current/production-baseline.md`、`docs/adr/README.md`。

**输入**：三类欠账。
其一，v0.1.19（V027 可编辑供应商、`/admin/models` 重做、`robots.txt` 修复）已于 2026-08-18
部署，但没有任务卡也没有 ADR —— 而本文件「变更管理」一节要求认证与核心实体变化必须先有
ADR。一个只读仓库的人会看到 V026 到 V027 之间凭空多出一张存加密凭证的表。
其二，`production-baseline.md` 仍写着 `v0.1.18` / Flyway V026，与线上不符；它在 README
的事实优先级里排第二，错在这里比错在别处严重。
其三，用户三次反馈界面小字过多。盘点确认这不是文案问题：`body` 从未设置 `font-size`，
每个组件相对浏览器默认值各自往下调，攒出 199 处声明、49 种取值，42 处 ≤11px，最小 9px；
同一个「次要说明文字」语义分散在 8 个类、5 种字号上。

**产出**：
1. 补 [ADR-0032](../adr/0032-generation-provider-credentials-are-database-backed.md)，含放弃
   中转站方案的负结果；补交付证据
   [`model-console-release-20260819.md`](../status/evidence/model-console-release-20260819.md)；
2. 更新生产基线到 `v0.1.19@be8601c` / Flyway V027，数据快照按 2026-08-19 实查刷新；
3. `globals.css` 建立八档字号标度并把 194 处声明迁移过去，`body` 补上基准字号；
   全站不再有 12px 以下的文字，信息流摘要从 13.5px 提到 15px；
4. 删减 26 处解释性小字：页面副标题一律压到一句话（最长 88 字 → 23 字），`/items`
   在无搜索时不再有副标题，`/ask` 输入框下与 placeholder 一字不差的重复说明删除，
   历史对话上的里程碑编号（「M5 加鉴权后按人区分」）删除；`/eval` 与 `/ops` 的量法注解
   保留内容但改为正文字号加竖线，不再排成灰色脚注；
5. 顺带修掉首页大标题缺星期的缺陷：`formatToday` 按早期的「星期三」写死 `.slice(2)`，
   而 `WEEKDAYS` 已改成「周三」，切完是空串，线上长期显示「2026年8月19日星期」。函数搬进
   `lib/datetime.ts` 并补两条回归测试；
6. 加 `type-scale.test.ts` 守住标度：断言八个 token 都在 `:root`、`body` 有基准字号、
   每条 `font-size` 都用 token、没有 token 低于 12px。手工逐条调字号已经做过三轮，
   每次都修好了眼前的页面、留下了产生问题的机制；
7. 提交架构核查报告并挂进 `docs/status/README.md` 的索引。

**边界**：不改数据库 schema、检索策略、采集与报告逻辑；不触发生产发布，不修改
`IMAGE_TAG`。`components/Timeline.tsx` 里那份重复的星期名表不在本卡范围内。

**完成标准**：`validate_spec.py`、`validate_docs.py` 通过；`apps/web` 的 typecheck、lint、
Vitest 与 production build 通过；渲染后全站没有 12px 以下的字号。

**验收说明**：Vitest `94 / 94`（新增 6 条）；`validate_spec.py` 与 `validate_docs.py` 通过
（149 份 Markdown、407 个本地链接）。本地 dev 实测计算样式：`body` 15px，整页仅 6 档
（12/13/14/15/16/27），12px 以下为 0；11 条旧文案在 10 个页面上均已消失。标度守卫非空转：
扫描到 200 条声明，195 条用 token，5 条为 `clamp()`/`em` 例外，注入 `font-size: 9px` 会失败。

### TASK-M5-031｜MiniMax 官方生成协议验证候选

**范围**：同一生成客户端增加 MiniMax 官方 Messages 和 Responses 入口，保持现有默认 Chat 行为。
不恢复模型控制台、不接任意中转、不改生产配置或模型目录。
**验收**：模拟三种协议的 JSON/SSE、拒绝无效响应与不受信任目标，仍使用业务 schema 校验；
发布前另用获准凭据验收真实模型、额度与价目。见 [ADR-0039](../adr/0039-opt-in-minimax-generation-protocols.md)。

### TASK-M5-032｜MiniMax 限额时自动切换到 DeepSeek

**范围**：在共用生成客户端配置可选备用，现有主模型仍由 PostgreSQL 选择。
**验收**：额度错误与限流分级、一次切换、冷却恢复、流式中断、实际模型与用量归因。
上线前通过隔离演练，并核验备用额度。见 [ADR-0040](../adr/0040-generation-failover-to-deepseek.md)。

### TASK-M5-033｜DeepSeek 备用日预算与到期任务优先级

**输入**：TASK-M5-032 已具备主备切换和恢复。持续刷新报告、推荐理由和后台结构化可能在冷却期间消耗备用额度。

**实现**：按 [ADR-0041](../adr/0041-deepseek-standby-budget.md) 为线上问答和到期日报分别预留日请求数。
在外部请求前由 Flyway V028 引入的 PostgreSQL 计数原子取额。保持已有任务、引用和发布记录；
被延后的后台生成等主用恢复后继续。

**验收**：隔离验证禁止后台付费备用、日报与问答额度独立、并发达到上限、到期日报规则输出和
MiniMax 恢复。生产发布另行核验迁移版本和实际用量。

### TASK-M5-034｜独立接入 Codex CLI 官方正式发布

**范围**：新增 OpenAI Codex CLI Releases 信源。ChatGPT 与 Codex 综合更新日志、其他受限 P0
信源及 VentureBeat 继续由生产调度隔离。

**实现**：为 GitHub Releases 适配器提供可选的官方 `/releases/latest` 入口。
Codex CLI 的列表响应 20 条约 6.7 MB，独立入口避免下载高频预发布的大量附件元数据。
其他 GitHub Release 源继续使用原有列表与游标。注册表默认关闭，由运营在生产验收后单条启用。

**验收**：正式版 `rust-v0.174.0`、`rust-v0.173.0`、`rust-v0.172.0` 来自 GitHub 官方 API。
在应用了 29 个迁移的隔离 PostgreSQL 中，三条均通过正文门禁。
沿用游标重放和清除游标后强制重放两次，内容、修订、原始记录都分别保持 3 条。
生产启用以官方最新正式版接口复验和调度状态为准。

### TASK-M5-035｜运维工作台首屏与状态口径

**读取**：AHR-FE-600、AHR-QSO-700、TASK-M5-008 和 TASK-M5-026。
**实现**：以可独立打开的离线预览验证生产概览、问答验收、模型运行和信源健康。
先区分历史评测与当前发布验收、主模型与实际出答模型、无新内容与全文失败。
**验收**：用脱敏固定样本回放上述差异。检查四页导航、详情和筛选，验证 Web 类型检查、单测和构建。
预览固定标注样本时间和数据口径，现有生产入口继续使用已发布页面。

### TASK-M5-036｜生产概览接入只读数据

**读取**：AHR-API-500、AHR-FE-600、AHR-QSO-700、ADR-0019 和 TASK-M5-035。
**实现**：在既有管理 API 下提供 PostgreSQL 概览投影，统计近一小时已完成的调度采集，
读取最新已发布日报和最近一轮已完成问答。Web 仅在当前请求通过既有 Bearer 鉴权后显示概览。
**验收**：隔离库覆盖空库、采集成功/失败、草稿与已发布日报、回答/拒答/失败及缓存复用；
Web 覆盖授权、数据不可用、无记录和缺失状态。备份监控未提供可读校验记录时明确标为未接入。
**边界**：保留现有入口、鉴权和服务边界。此卡只接生产概览，不改现有调度、备份或报告流程。

### TASK-M5-037｜问答验收绑定运行配置与评测记录

**读取**：AHR-RAG-400、AHR-API-500、AHR-QSO-700、ADR-0019、ADR-0033 和 TASK-M5-035。
**实现**：从 AI Service 读取构建提交、主用生成模型及配置、标准问答提示词版本和检索配置。
Core API 沿用管理读鉴权，通过内网令牌读取运行元数据。问答验收页逐项比对版本化评测记录。
**验收**：同配置通过与未通过、版本不符、运行字段缺失、历史评测字段缺失及上游不可用分别验证。
评测摘要只采纳来源一致的配置元数据；历史黄金集保留原有指标。评测范围为冻结集上的主用问答配置。
**边界**：不发起线上评测、模型探测或切换，不改变检索、生成、服务归属或公开评测门禁。

### TASK-M5-038｜模型运行接入只读数据

**读取**：AHR-API-500、AHR-QSO-700、ADR-0040、ADR-0041、TASK-M5-008 和 TASK-M5-037。
**实现**：沿用管理读鉴权，展示运行中的主用与备用配置，以及最近生成的已发布问答和缓存复用。
仅用明确缓存未命中且有新计时的轮次计算 30 天整轮耗时，展示样本、阈值和样本不足状态。
**验收**：离线回放主用、备用、旧配置、缓存复用、无模型出答、失败和缺少计时等记录；
核对缓存沿用的耗时不进入统计，零样本不显示为零耗时。
**边界**：只读取运行配置和现有 PostgreSQL 记录，保留模型路由、问答写入和现有公开运行页。

### TASK-M5-039｜信源健康接入只读数据

**读取**：AHR-SOURCE-900、AHR-API-500、AHR-FE-600、AHR-QSO-700、ADR-0019 和 TASK-M5-035。
**实现**：展示所有登记信源的配置、覆盖与实际启停、最近已结束的调度轮询及近 24 小时全文门禁。
详情保留成功轮询的实际计数。门禁按信源和尝试时间独立计数，区分通过、仅元数据和拒绝。
**验收**：隔离库覆盖空登记、运维暂停覆盖、成功无新内容、轮询失败、手动与调度区分、门禁时间边界。
Web 验证默认关注、全部与暂停筛选、缺少权限和读取失败。
**边界**：沿用管理读权限与现有 PostgreSQL 表，保留原信源后台和采集策略。

### TASK-M5-040｜运维入口与只读权限验收

**读取**：AHR-FE-600、AHR-API-500、AHR-QSO-700、ADR-0019、[ADR-0057](../adr/0057-browser-sessions-for-read-only-operations.md) 和 TASK-M5-036 至 TASK-M5-039。
**实现**：侧栏统一使用「运维」，工作台内切换四个页面。Web 通过独立运维会话控制浏览器访问，Core API 仍检查 VIEWER Bearer。旧信源后台链接跳转到信源健康。
**验收**：离线覆盖无会话、有效、伪造、过期、轮换、跨站登录与退出，以及四页导航和 VIEWER 禁止写入。Web 测试、类型检查、构建和 GitHub CI 通过。
**边界**：保留公开评测和运行统计地址，保留核心鉴权、数据库、信源配置和生产部署边界。

### TASK-M5-041｜运维工作台免登录只读

**依据**：AHR-FE-600、AHR-API-500、AHR-QSO-700、ADR-0019、[ADR-0058](../adr/0058-public-read-only-operations.md)。
**实现**：四页直接显示只读状态。由服务器固定使用 VIEWER 读取，缓存最近快照。公开页面仅展示允许公开的字段。
**验收**：无需凭据可打开和切换四页、服务端凭据不写入响应、公开状态省略配置指纹和详细故障、读取失败提示与缓存刷新、已有 VIEWER 写入拒绝测试通过。

### TASK-M5-042｜生产概览接入备份 SHA‑256 校验状态

**依据**：AHR-QSO-700 §7、AHR-API-500、AHR-FE-600、[ADR-0059](../adr/0059-read-only-backup-verification.md)。
**实现**：后台只读核验现有最新备份和校验清单，固定状态卷交给 Core API。访客查看时间与通过、失败或未校验状态。
**验收**：离线验证正确摘要、不匹配、缺失、轮换、读取异常和过期记录，核对公开响应省略备份路径和摘要。备份任务和信源配置保持既有设置。

### TASK-M5-043｜采集页保留上次成功快照并重试

**依据**：AHR-FE-600 §4、TASK-M5-039、TASK-M5-041 和 ADR-0058。生产 2026-12-12 00:13:58（北京时间），
Core API 信源快照查询触发取消。现有页面在读取失败时省略列表，无法判断上次采集结果。

**实现**：复用 Web 进程内快照读取器。成功快照通过校验后保留，暂时读取失败时展示原快照和原读取时间。
无历史快照时提示暂无可用快照。重试遵守已有失败缓存、合并并发请求并保留当前筛选。

**验收**：离线回放正常读取、超时保留旧快照、无历史快照、重试恢复及鉴权失败。服务器改动限于 Web 只读展示和缓存。

### TASK-M5-044｜缩短信源快照的最近轮询查询耗时

**依据**：AHR-API-500 §5、AHR-FE-600 §4、TASK-M5-043。生产只读查询计划逐信源扫描历史轮询，
按结束时间与 ID 排序后取首条。24 小时全文统计已具备按信源与尝试时间读取的索引。

**实现**：通过 Flyway 为已结束的调度结果增加按信源、结束时间和 ID 排序的部分索引。
保留现有查询以及最近轮询、24 小时统计和筛选口径。

**验收**：在校验过的生产备份副本上对比索引前后的查询计划、缓冲区访问与耗时，
逐字段核对全部信源结果，并覆盖结束时间并列、手动轮询、未结束轮询、快照时间与 24 小时边界。

**离线结果**（2026-12-12）：152 个信源、731,287 条轮询、48,804 条全文尝试。固定备份时间，
预热后各执行 15 次，查询中位数从 3,382.4 ms 降至 3.9 ms。最近轮询子查询的排序从 152 次降为 0，
整体快照的缓冲区访问从 727,819 次降至 1,115 次。全部行与筛选一致，边界用例通过。
索引约 1.52 MiB，隔离库建索引用时 1.16 秒。生产发布需观察建索引期间的轮询写入。

### TASK-OPS-001｜阻断单个慢信源拖停采集

**范围**：scheduled crawl 总时限、下载/解析分段耗时、同批后续信源恢复；不变更数据库结构、
公共 API、报告流水线或生产配置。沿用 ADR-0028 的 PostgreSQL 领取与幂等写入。
**验收**：离线重放异步下载卡住和同步 PDF 解析卡住，两个超时均按阶段归因、不遗留子进程，
后续信源仍采集成功；未完成的运行可收口，已提交结果不被超时覆盖。
**后续**：真实流量下的慢源分布、日志保留和 2C4G 内存预算须在另一个发布前任务核验。

### TASK-OPS-002｜校准生产监控与通知重试

**依据**　AHR-QSO-700 §6–7、ADR-0059、V016 的有效启用状态。

**范围**　监控只读备份校验进程发布的状态，分别判断观测时效、归档年龄和校验结论。
信源停滞只统计实际启用的信源。保持备份任务、信源配置、检索逻辑和公开接口不变。

**通知**　未校验的归档有 240 秒校验窗口。告警和恢复均按渠道记录投递结果，失败后至少间隔
60、120 秒重试，连续三次失败后冷却 15 分钟。故障解除时取消未送达的告警。

**验收**　离线回放状态过期、轮换、校验失败、暂停与恢复调度、通知部分失败和恢复。
发布时同时更新监控脚本、只读状态卷挂载和 AI Service，核对旧镜像与脚本可回滚。

### TASK-OPS-003｜报告只能链接公开事件

**依据**　AHR-FEAT-104/105、AHR-API-500 §2、ADR-0025。
**范围**　日报、周报、月报中的“查看事件脉络”与事件详情共用公开条件。
内部事件仍用于分组计数，只有可公开阅读的时间线才返回 `storySlug`。
保留条目、顺序、来源和阅读原文入口，不改聚类、发布门禁和历史数据。
**验收**　核对单一信源、评分缺失、低分、未发布、无事件、恰好达标及多源达标样本。
逐期对照报告条目、原文、事件数和可访问链接，三种周期均验证服务端渲染。

### TASK-OPS-004A｜保留事件身份和历史报告关联

**依据**　AHR-DATA-300 §8、AHR-API-500 §2、[ADR-0060](../adr/0060-stable-story-links.md)。

**范围**　按内容成员复用事件 ID 与网址。保留窗口外和人工锁定事件，合并旧地址解析到
当前事件，拆分沿原主条目保留身份。维持现有聚类评分和公开条件。

**验收**　隔离回放连续聚类、窗口移动、合并、拆分、锁定及失败回滚。核对报告条目、
网址、时间线和非公开事件，禁止写入生产库。

**离线记录**　2026-12-12 在 PostgreSQL 16 隔离副本回放当日 00:04 的备份。
旧实现一次重算后，报告中的 9 个公开地址全部失效。修复版按 30、30、14 天窗口
连续执行，9 个地址均保留，3,644 个报告条目的内容、原文、事件 ID 和地址均未变化。
首轮移除 1 条已标重复且未出现在报告中的内容关联，新增 2 条关联。
在迁移测试库设置 `AHR_STORY_TEST_PORT` 和测试连接的 PG 环境变量，进入
`apps/ai-service` 执行 `python -m pytest --noconftest -q tests/test_story_identity.py`。
测试在会话临时表中重放，事务退出时回滚。

### TASK-OPS-005｜问答尝试与结果追踪

**依据**　AHR-API-500 §4、AHR-QSO-700 §5。沿用现有请求 ID、可选的 OpenTelemetry
和 `rag_query.metrics`，不变更检索、模型路由、信源和数据库结构。

**范围**　Web 为每次 POST 生成新的 `request_id`，向 AI Service 传递。点击重试时
复用逻辑问题 ID 并递增尝试序号，手动提交另起一组。这两个客户端字段只供关联。
Web 的 `rag.attempt` 记录一次转发的终态、原因与耗时。完整回答帧、错误帧、
取消、超时及提前结束互斥。收到完整回答后关闭连接不能再记为取消。连接取消
不能证明用户点击了停止。转发完成也不能证明浏览器已显示回答。

AI Service 的 `total_ms` 截至作出回答决定，含已执行的核验。Web 的 `latency_ms`
从接收请求到转发终态，两者不相加。缓存保留原引用与原始查询关联，耗时按本次计算。
记录本次观测到的去重候选数，未收到结果时留空。先提交问答，再尝试保存候选轨迹。
取消和断流只在转发日志记账，不为此伪造问答。请求 ID 仅保存到内部记录，
不进入公开会话或缓存。日志不含原问题、回答、引文、日期条件及异常原文。

**验收**　离线覆盖回答、澄清、空检索、拒答、生成失败、缓存、写入异常和读回失败。
用模拟流核对拆包、首帧前后超时、取消与重试、流中断、去重及内容脱敏。
在 AI Service 执行 `python -m pytest -q`，在 Web 执行 `npm test`。

### TASK-OPS-006｜恢复普通问答的默认缓存读取

**范围**　Web 转发普通和流式问答时，缺失或空白的 Cache-Control 使用 `max-age=0`，
避免 Node 自动补入 `no-cache`。保留调用方显式刷新指令、Web 禁用 fetch 缓存的设置
和浏览器响应头。AI Service 仍按 ADR-0017 和原有日期、实体、版本约束判定是否复用。

**验收**　离线核对两条路径实际发出的请求头和 AI Service 的跳过缓存判断。
普通请求允许查缓存，显式 `no-cache` 或 `no-store` 跳过读取。检查引用、流式事件、
日期与尝试记录，复跑语料变化、跨日期和拒答不缓存的回归。

### TASK-OPS-007｜问答运行的缓存统计与 Agent Trace

**范围**　沿用运维状态的只读快照和公开问答链接。记录本轮是否主动跳过答案缓存、
缓存与向量准备耗时。近 30 天按已区分刷新意图的落库记录统计。精确和语义命中之和
除以两类命中与普通未命中之和，主动刷新单列，旧记录和未走缓存的轮次不进分母。

**验收**　最近 12 轮分开展示本次实测耗时、候选数和结果。命中时只链接可核实的原始检索，
不套用原轮耗时。覆盖空数据、缺失原记录、不同日期、拒答、刷新及旧快照兼容。
核对状态页不含问题、原文、内部请求标识或配置指纹。保持现有检索、信源及存储结构。

### TASK-M5-045｜运维状态可视化

沿用 ADR-0058 的四个只读地址和服务端数据接口。侧栏进入运维状态，页内按概览、采集和
问答组织，问答下区分运行与质量验收。概览区分失败、缺记录和最近执行结果，采集保留
上次快照与重试，运行用同一刻度对照 p50、p95 与阈值，验收区分当前配置与历史评测。

验收覆盖访客导航、缺失数据、采集重试和筛选、超标与样本不足、配置差异和历史基线。
检查 1440 与 1920 两档布局。禁止输出只读凭据、备份路径、配置指纹及内部错误。

### TASK-M5-046｜P3 问答等待、追踪交互与宽屏阅读

**范围**　沿用 AHR-FE-600 §4 及 TASK-OPS-007 的统计口径。一次请求只装配一次模型配置，
在工作线程加载系统信任根，仅同轮供应商客户端共用 TLS 验证上下文，分别关闭连接。
保留请求限额、支出检查、缓存、检索、信源与证据校验行为。浏览器按帧合并草稿片段，
直接显示最终答案。追踪筛选无需等待脚本加载。

**离线对照**　在 Python 3.12、HTTPX 0.28.1 下，设置 PYTHONPATH 为 apps/ai-service/src，
用同一份 `scripts/bench_ask_stream.py` 分别加载 2065d19 与候选代码。单次预热后各取 3 次中位数。
禁用代理，替代限额、数据库与模型调用，固定流水线延时。时间从进入流式处理函数算起，
首个阶段事件在模拟流水线入口发出，整轮截至读取到答案事件。单位为毫秒。

| 场景 | 客户端准备 | 首个阶段事件 | 检索 / 生成 / 核验固定值 | 其他固定值 | 整轮 |
| --- | --- | --- | --- | --- | --- |
| 首问 | 826.2 → 272.9 | 826.3 → 272.9 | 1133 / 2181 / 138 | 465 | 4766.1 → 4214.4 |
| 追问 | 823.6 → 276.5 | 823.7 → 276.6 | 1137 / 7871 / 112 | 2193 | 12187.1 → 11620.2 |

结果只反映本机客户端初始化与流式传递开销。生产模型首字、跨网延迟与真实生成速度需另测。

**验收**　离线 Chromium 覆盖 1440×900 和 1920×1080。检查等待、停止、断流重试、日期、
长文定位、原文面板及缓存溯源。仅加载追踪 HTML 和样式，旧版首次点击缓存命中仍有 6 行，
新版第一帧显示 2 行。1920px 下问答、追踪区宽度分别由 1410、1280px 增至 1480px，
全部动态由 1100px 增至 1300px，正文及操作区不横向溢出。

### TASK-M5-047｜P6 问答进度与慢轮耗时

**依据**　AHR-RAG-400 §2、§5、§9–10，AHR-API-500 §4，ADR-0017、0023、0036。分离同步
查询和流式响应，降低缓存指纹查询开销。保留同一事务中的召回顺序、证据校验、模型请求和缓存键语义。

**验收**　复测慢查询下的首个检索反馈和并发响应，验证断连清理、异常传播、引用顺序、
数字核验失败时拒答及缓存复用。常规问答的 `metrics.timing_ms` 记录检索前耗时、
从生成开始到首个内容片段和首段可展示草稿的时间、数字核验及修复分别耗时。
这些时间不能和 `stages_ms` 相加。模型报告用量时，`stage_tokens` 分开记录生成、核验、修复，
只按原合并值计费。缓存复用不继承原轮的计时和用量。

**对照**　以 ee1a471 为基线，2026-12-17 在 PostgreSQL 同一只读快照交替测量 6 轮。
旧查询中位 71.39 ms，精确指纹 30.58 ms，按天指纹 2.20 ms，分段数和最新时间相同。
将两个版本的 apps/ai-service/src 分别设为 PYTHONPATH，使用 `python scripts/bench_rag_progress.py`
回放固定等待，7 次取中位数。双并发下最后一个读者收到 plan 帧的时间从 282.76 ms 降至
0.24 ms，整轮从 437.64 ms 降至 310.50 ms。单轮整轮从 297.24 ms 增至 300.16 ms。
这组离线数据只验证进度投递和并发调度，真实模型与公网耗时需要发布后单独验证。

### TASK-M5-048｜P6-B 数字核验与慢检索

按 [ADR-0061](../adr/0061-bounded-numeric-edits-and-keyword-plan.md) 执行。
缩短局部数字修正，覆盖比较漏判，隐藏正文和流式草稿的内部证据代号。
在同一生产语料副本上测量关键词查询，逐题比对有序结果、分值与来源。
使用历史评测和原文回放，核对不安全数字、引用错位和无证据拒答。
任何正式部署、信源调整和在线模型重跑均不在此卡内。

**离线复核**　2026-12-17，基线 ee1a471，同一生产备份的只读副本，128,028 个活动分段。
运行 `scripts/bench_rag_keyword_snapshot.py` 和 `scripts/bench_rag_numeric_snapshot.py`，
分别传入基线的 retrieval.py 和 answer.py。以当前 AI Service src 为 PYTHONPATH，
通过 PG 环境变量指定隔离库，固定回环地址。仅保存汇总，不提交备份、用户问题或原文。

- 207 组历史检索与 90 道冻结题交替执行 A/B。297 组有序结果及分值完全一致。
  关键词检索 p50 从 126.421 降到 57.135 ms，p95 从 5176.517 降到 205.011 ms。
  词频统计 p50 从 10.225 升到 12.590 ms。各阶段分位数不能相加。
- 回放 313 轮，1,188 条引用均能定位到原文，3 轮早期回答仅有来源列表，未推测句内位置。
  19 轮拒答维持拒答，隐藏其中 3 轮残留的草稿。对 105 个历史问题禁用缓存并返回空候选，
  102 个证据型问题均拒答，3 个站内统计问题与直接查询相同。
- 在引用原文有相同量值的回答中人为改错一处，得到 61 对纠错样本。修正后正文、引用和声明相同。
  完整修正与局部修正的 JSON 中位长度为 2,999 和 63 字节。五轮取中位，解析、核对与引用绑定从
  0.257 增至 0.755 ms。该对照仅测协议和本机代码，未重新调用模型，无法推算线上整轮耗时。

### TASK-M5-049｜P6-D 首段等待、数字复核与跨段摘录

按 [ADR-0062](../adr/0062-compact-drafts-and-citation-excerpts.md) 执行。
对照 cd35286，固定问题、时间和证据，分开报告首段、生成、数字核验、引用与拒答。
跨段引用要能看到各自原文中的数值，兼顾缓存复用和历史回读。保持召回、信源配置与对外契约。
本卡不部署。

**离线结果**　以 AI Service 的 src 为 PYTHONPATH，执行 `python scripts/bench_rag_citation_replay.py <cd35286 的 answer.py>`。
在 90 题存档中，89 份带行内编号的答案共 303 个引用。将已发表正文转回带编号的草稿，置空声明，
交替回放 7 轮。对应到所在句的引用从 285 个增至 303 个，正文和编号次序一致。另核对 72 份历史数字核验输出的解析。
这验证的是正文内的位置，不衡量事实真伪。两道定题同一只读快照内各 10 个命中段，批量与逐个展开的父块完全一致。
真实模型的首段和整轮多次对照仍待验收，历史门禁结果不可代替当前模型表现。

### TASK-M4-005｜精确版本的官方发布说明

**依据**：AHR-RAG-400 §8、§10，[ADR-0042](../adr/0042-exact-github-release-evidence.md)。
**验收**：重放 OpenAI Java SDK v4.119.0、相近旧版本和缺失版本。目标官方分块进入证据集并可绑定引用，旧版本不挤占证据位，缺失版本保留拒答。对照通用检索的限额与去重行为。

### TASK-M4-006｜问答断流重试与切换隔离

**依据**：AHR-API-500 §4、AHR-SPEC-000 §4。
**验收**：离线回放正常回答、最终回答前断流与重试、生成中新建对话。原问题可以重试，已有回答保留，旧请求的输出和会话标识不写入新对话。代理将取消信号传给上游。
安装 Web 和 E2E 测试依赖后，在 `apps/web/e2e` 运行 `npm test -- --config playwright.offline.config.ts` 回放。

### TASK-M4-007｜中文追问与时间窗口回归

**依据**：AHR-RAG-400 §3、§9–§11，[ADR-0043](../adr/0043-preserve-rag-followup-time-scope.md)。
**验收**：用冻结时钟和官方发布说明片段回放中文追问，检查前文实体、时间继承及覆盖、原文引用、缺证据拒答和不同时间范围的缓存隔离。

### TASK-M4-008｜问答时间范围与证据日期

**依据**：AHR-RAG-400 §3、§9，AHR-API-500 §4。
**验收**：回放跨周、跨月、滚动窗口和手选日期。答案、日期选择器和追踪使用同一组边界，发布和收录日期分别传递。验证已保存回答和缓存还原。

### TASK-M4-009｜中文多实体追问回归

**依据**：AHR-RAG-400 §3、§8、§10–§11，[ADR-0044](../adr/0044-resolve-multi-entity-followups-before-retrieval.md)。
**验收**：离线回放顺序指代、显式点名、歧义澄清与指定时间缺证据。引用必须来自所选实体，澄清和拒答分别呈现。

### TASK-M4-010｜弱相关证据与正确拒答的离线对照

**依据**：AHR-RAG-400 §8–§10、§14，AHR-QSO-700 §8，[ADR-0045](../adr/0045-refuse-when-no-scored-citation-passes.md)。
**验收**：同题对照官方支持段落和版本相近或同页弱相关段落，验证最终声明与引用锚点。分别记录
可答题误拒和不支持的句子—引用对，验证未达标引用不能挽救无证据的答案。结果见
[离线回放记录](../status/evidence/rag-evidence-abstention-replay.md)。

### TASK-M4-011｜高相关分的错误引用回放

**依据**：AHR-RAG-400 §9–§10、§14，[ADR-0046](../adr/0046-check-verifiable-citation-details.md)。
**验收**：用版本错配、同页错段和反用价格分母的固定高分草稿，与有充分原文的问答配对，分别记录
漏拦和误拒；同页有支持段落时引用改指该段。见[回放记录](../status/evidence/rag-high-score-citation-replay.md)。

### TASK-M4-012｜扩大冻结引用评测集

**依据**：AHR-RAG-400 §8–§10、§14，[ADR-0047](../adr/0047-check-joint-citations-and-explicit-price-units.md)。
**验收**：对照跨段联合证据、计价单位错配和中英文改写，核对最终正文、官方 URL 和原始段落。
分别记录预期拒答的漏拦、可答题误拒与缺引用。见[回放记录](../status/evidence/rag-frozen-citation-suite-20261208.md)。

### TASK-M4-013｜冻结集真实检索与生成

**依据**：AHR-RAG-400 §8–§10、§14，[ADR-0048](../adr/0048-cite-exact-token-price-conversions.md)。
**验收**：将同一冻结原文装入临时 PostgreSQL / pgvector，用真实嵌入、召回、重排和生成检查每条回答。
补测同单位的普通输入、缓存输入和输出报价，以及缺少输出价时的行为。分别记录误拒、漏拦和角色串用。
见[核验记录](../status/evidence/rag-frozen-live-eval-20261208.md)。

### TASK-M4-014｜同单位报价换列对抗回归

**依据**：AHR-RAG-400 §9–§10、§14，[ADR-0049](../adr/0049-bind-token-prices-to-billing-roles.md)。
**验收**：固定官方原文与引用，重放普通输入、缓存输入和输出价格的所有非原序排列。
正确报价引用对应原文，错误报价或错列引用被拦截。部分有据时保留正确句及其引用。
分别记录漏拦和误拒，见[回放记录](../status/evidence/rag-price-role-replay-20261208.md)。

### TASK-M4-015｜时效性离线对照

**依据**：AHR-RAG-400 §3、§6、§10、§14，[ADR-0050](../adr/0050-apply-explicit-and-present-rag-windows.md)。
**验收**：同一实体回放现在、指定日期和历史版本，混入更正前后的原文。核对实际检索窗口、
回答中使用的日期和原文引用；缺证据时拒答。分别记录旧证据误用、后发证据误用和误拒。
见[回放记录](../status/evidence/rag-freshness-replay-20261208.md)。

### TASK-M4-016｜同窗内的通知更正核验

**依据**：AHR-RAG-400 §7–§10、§14，[ADR-0051](../adr/0051-resolve-fine-tuning-cutoff-corrections.md)。
**验收**：OpenAI 自助微调的旧通知和官方更正共用同一检索窗口。当前引用更正，更正前引用旧原文；
证据不足时明确拒答。核对事件折叠和语义缓存隔离，分别记录旧证据误用、历史错引和误拒。
见[回放记录](../status/evidence/rag-same-window-correction-20261208.md)。

### TASK-M4-017｜第二组官方公告的更正核验

**依据**：AHR-RAG-400 §7–§10、§14，[ADR-0052](../adr/0052-reuse-official-date-correction-resolution.md)。
**验收**：用 GitHub Enterprise Cloud 自托管 runner 的原公告和更正做同窗回放，核对当前与历史的
日期和原文引用，缺少有效性证据时拒答。另验证 Data Residency 的适用范围和跨主题缓存隔离。
分别记录旧证据误用和误拒，见[回放记录](../status/evidence/rag-github-runner-correction-20261208.md)。

### TASK-M4-018｜官方公告更正的真实检索验收

**依据**：AHR-RAG-400 §7–§10、§14，[ADR-0052](../adr/0052-reuse-official-date-correction-resolution.md)。
**验收**：在隔离 PostgreSQL / pgvector 中，用真实嵌入、混合召回和重排核对两组公告。
要求同窗中的新旧原文都进入更正核验，最终答案只引用与提问时间、适用范围相符的原文。
分别记录漏召回、核验前遗漏和召回后选错，见[验收记录](../status/evidence/rag-notice-retrieval-20261208.md)。

### TASK-M4-019｜问答输入与窄屏引用

**依据**：AHR-FE-600 §4、§6，AHR-API-500 §4。
**验收**：提问前显示自动或手选日期。等待时可停止，停止或断流后可按原问题和日期重试，
并保留用户在等待期间开始的新草稿。窄屏点引用直接查看对应原文段落、来源日期和原文入口。
截断的回答不进入对话，迟到的事件不能覆盖下一次提问。
用 `apps/web/e2e` 下的 `npm test -- --config playwright.offline.config.ts` 验证桌面和窄屏，不启动项目服务。

### TASK-M4-020｜桌面问答阅读体验与报价证据核验

**依据**：AHR-FE-600 §4、§6，AHR-RAG-400 §7–§10、§14。
**验收**：用 DeepSeek 官方模型和费率事实做有价目及缺价目回放。用同一问题拆测关键词召回的
活跃文档计数、词频及匹配排序，复用已有计数并核对候选和得分。问答页以问题、正文和原文引用
为主，等待状态随流事件更新，技术明细按需展开。保留日期选择、停止及断流重试。
见[回放与计时记录](../status/evidence/rag-deepseek-reading-20261209.md)。

### TASK-M4-021｜区分 DeepSeek 现行费率与历史报价

**依据**：AHR-RAG-400 §9–§10、§14，[ADR-0053](../adr/0053-require-current-deepseek-tariff-evidence.md)。
**验收**：用同一生产问题离线回放官方价目与缺价目两种证据条件，并混入旧版报价。
有官方价目时核对模型、时段、币种、计价类别和原文引用；缺价目时保留有引用的模型信息，
明确无法确认现价。历史报价查询沿用原流程。
见[离线对照记录](../status/evidence/rag-deepseek-current-price-20261209.md)。

### TASK-M4-022｜离线回放 DeepSeek 中英文官方价目入库

**依据**：AHR-SOURCE-900 §5、AHR-INGEST-1000、AHR-RAG-400 §9–§10、[ADR-0053](../adr/0053-require-current-deepseek-tariff-evidence.md)。
**验收**：隔离回放中英文官方 HTML，核对全文门禁、原始 HTML 校验和、重复抓取与清空游标重放的幂等性。
模型及版本、峰谷时段、币种和三类计价字段须保留在可引用分块中。用同一问句混入同类历史价格，
分别核对美元和人民币报价及原文链接。
见[隔离回放记录](../status/evidence/deepseek-tariff-ingestion-replay-20261209.md)。

### TASK-M4-023｜同链接调价、现价缓存和历史引用

**依据**：AHR-INGEST-1000 §5、§11，AHR-RAG-400 §9–§11，[ADR-0053](../adr/0053-require-current-deepseek-tariff-evidence.md)。
**验收**：沿用双语价目原链接模拟调价，每份价目只新增一条修订，重复和清空游标重放均不增修订。
同一道问题只引用新版正文和费率，已保存的旧回答仍能打开旧段落，内部可核对当时的原始 HTML。
验证新版入库后不再命中旧价缓存，新版入索引后可重新生成并缓存。
见[调价回放记录](../status/evidence/deepseek-tariff-revisions-20261209.md)。

### TASK-M4-024｜桌面问答阅读与引用面板

**依据**：AHR-FE-600 §4、§6，AHR-API-500 §4。
**验收**：桌面突出问题与答案正文，合并日期和会话工具并默认折叠检索追踪。
Radix 引用面板按编号显示原文，验证鼠标打开、键盘关闭、焦点恢复与原文跳转。
提交即显示等待和停止，断流重试携带原问题和日期。用既有 Playwright fixture 复测桌面和窄屏，
不启动应用服务。

### TASK-M4-025｜桌面问答工作区

**依据**：AHR-FE-600 §4、§6，AHR-API-500 §4。
**验收**：默认展示最新轮，顶部切换轮次，左栏恢复历史，长回答仅在阅读区滚动。
输入和日期在桌面可视范围内可操作。离线复测桌面、窄屏、停止、断流重试及引用原文。

### TASK-M4-026｜追问改写降级时保留版本对象

**依据**：AHR-RAG-400 §10、§11，AHR-API-500 §4。
**验收**：冻结 OpenAI Java SDK v4.119.0 原文和同日干扰样本，回放备用模型不可用于改写时的中文追问。
对象明确时继承产品、版本和日期并引用官方原文；对象不明时澄清；缺少目标原文时拒答。

### TASK-M4-027｜桌面问答间距与引用列表

**依据**：AHR-FE-600 §4、§6。
**验收**：在 1440px 和 1920px 下核对站点导航、会话栏和阅读区的间距与层次。
列表仅展示来源和短原文，从正文或列表打开同一证据面板可读完整摘录并跳转原文。
长回答滚动时输入框和日期可见。离线验收，不启动应用服务。

### TASK-M4-028｜精确版本追问的官方原文实体别名

**依据**：AHR-RAG-400 §6、§10、§11。
**验收**：使用生产库 v4.119.0 的 SDK 名称与仓库、厂商主题标注离线回放。跳过改写仍可引用
日期范围内的精确官方发布说明。覆盖同日旧版、其他仓库同版本、日期越界、指代不明和缺证据。

### TASK-M4-029｜多厂商模型发布和能力证据

**依据**：AHR-RAG-400 §3–§10、ADR-0054。
**验收**：同一道复合问题对照单路和双路离线结果。按厂商核对模型、发布日期和原文引用。
区分厂商自报、独立实测与证据缺口，覆盖旧闻、转述、型号错配和日期边界。

### TASK-M4-030｜保留官方模型公告并按型号检索评测

**依据**：AHR-RAG-400 §5–§10、ADR-0055。
**验收**：用 TASK-M4-029 同一生产备份复跑原题，对照官方公告的候选与最终引用覆盖、发布日期、
厂商归属和整轮耗时。按已核实型号区分厂商自报、第三方实测及不可比的证据。
用主用 MiniMax 复测正式型号、别名、预览日期，记录能力证据阶段是否需要再次生成。

### TASK-M4-031｜当日资讯简报与问答失败重试

**依据**：AHR-RAG-400 §3–§10、ADR-0056。
**验收**：三种同义的当天资讯问法使用同一时间口径并按事件选取原文。回放正常完成、提前结束和
真正缺证据，确认生成故障按原请求重试，记录未完成原因，日期及原文引用可追溯。

### TASK-M5-052｜P7-C 积压队列与限流发布验收

- 保持批量与模型预算不变，按入库时间为超过 24 小时的任务保留处理机会，覆盖无发布日期内容。
- HTTP 400 暂缓 24 小时后排到正常任务之后，HTTP 429 交给共享冷却，避免立即重复请求。
- 复核备份、副本、校验和、回滚镜像。只更新处理进程，以原有调度、只读统计及隔离测试验证恢复。

### TASK-M5-053｜P8-B 全站阅读界面

- 八个主入口共用导航、搜索、字号、卡片和操作区。保留当前 URL、来源、追问、引用定位和只读权限。
- 采用已确认的 P8-A 布局。仅展示接口可证的数据，收藏与关注保存在本机，不传送用户偏好。
- 用离线数据渲染正式组件，验收 1440×900 与 1920×1080。前端不发布。

### TASK-M5-054｜P8-C 阅读界面发布验收

- 补齐本机收藏导出和可分享的筛选条件，验证筛选返回、来源、只读运维和公开问答入口。
- 核对最新备份及异机校验、回滚镜像和可用空间。通过 CI 后只更新 Web，核对八个模块及真实数据的跨页链接。
- 核心阅读链路异常时恢复原 Web 镜像。不得更改采集、检索、信源或其他服务。

## 4. AI IDE 统一提示词

将以下提示词与本目录一并交给任一 AI IDE：

```text
你正在开发 AI Hot Radar。先完整阅读 README.md、00-master-spec.md，
再阅读当前任务对应的专项文档和 config。先检查仓库现状，不要假设尚未存在的代码。

本次只执行任务卡：<TASK-ID>。
请先输出：1) 需求理解；2) 将修改的文件；3) 验收命令；4) 风险。
随后直接实现、运行测试并修复，直到满足 Definition of Done。

不得静默改变已锁定技术决策，不得扩大到后续里程碑，不得用 mock 代替任务要求的
真实信源验收。发现规格冲突时停止实现并指出文档 ID 和冲突位置。
最终汇报：完成项、关键设计、测试证据、未完成/风险、建议的下一张任务卡。
```

## 5. 代码审查清单

- 是否引入了文档未授权的新基础设施？
- 是否保持 Java/Python 契约一致？
- 是否有状态推进但无幂等/版本检查？
- 是否把 Redis 当事实源或把正文塞进消息？
- 是否将 LLM 自由文本直接信任入库？
- 是否把文章重复和事件相同混淆？
- 是否引用 AI 摘要而非原始 passage？
- 是否为外部请求设置超时、重试、host 限速和 SSRF 防护？
- 是否同步迁移、契约、测试和文档？
- 是否保留用户已有改动，避免无关重构？

## 6. 变更管理

新增 `docs/adr/NNNN-title.md`，格式：背景、决策、备选、后果、回滚、日期。以下变化必须 ADR：数据库/队列/搜索引擎、服务拆分、身份认证、RAG 检索策略、核心数据实体、公开 API 破坏性变更。
