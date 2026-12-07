# 23｜生成模型与供应商凭证：现在怎么配，为什么没有界面

> 2026-08-29 重写。此前这一章描述的是 `/admin/models` 控制台，那个页面已经删除
> （[ADR-0033](../adr/0033-generation-console-removed-model-stays-database-backed.md)）。
> 加密信封与中转站负结果的设计记录仍保留在
> [ADR-0032](../adr/0032-generation-provider-credentials-are-database-backed.md)。

## 1. 配置分成两半，来源不同

| 配的是什么 | 来源 | 怎么改 |
|---|---|---|
| **用哪个模型** | `generation_model_config` 单行 + `generation_model_catalog` 价目 | 改数据库（迁移或一条 SQL） |
| **发到哪、用哪把钥匙** | `LLM_BASE_URL` / `LLM_API_KEY` 环境变量 | 改 `infra/compose/.env` + 重建生成侧容器 |

这个分法不是设计出来的，是砍剩下的：模型那半在生产验证过（2026-08-11 从 `deepseek-chat`
切到 `deepseek-v4-flash`，2026-12-07 切到 `MiniMax-M4`），凭证那半的写入界面没验证通过，被删了。

`generation_provider_config` 表还在，行内容是 `env://LLM_BASE_URL` 占位符，密文为 NULL。
它现在只有回落语义：地址是占位符就用环境变量，密文是 NULL 就用环境变量。没有任何代码
往里写。

## 2. `.env` 里的 `LLM_MODEL` 不是运行中用的模型

这是本章最容易踩的一条，而且真的踩过。

[`build_client_from_env`](../../apps/ai-service/src/ahr/processing/llm.py) 只要能连上数据库，
就从 `generation_model_config` 读模型；`LLM_MODEL` 仅对没有 `DATABASE_URL` 的隔离测试和
命令行工具生效。所以生产 `.env` 长期写着 `deepseek-chat`，而实际跑的是 `deepseek-v4-flash`，
两者相差了 17 天和 4,867 次调用都没人发现。

约定：**两处保持一致**。`.env.example` 里已经写上了这条注释。

想确认线上究竟在跑什么，不要看 `.env`，查调用记录：

```sql
SELECT model, count(*), min(created_at)::date, max(created_at)::date
  FROM llm_usage GROUP BY 1 ORDER BY 2 DESC;
```

## 3. 换模型

1. 目标型号必须先在 `generation_model_catalog` 里且 `enabled`，带完整价目
   （`input/cached_input/output_cny_per_million`）—— 缺价目不会报错，只会让 `/ops` 的成本
   归因退回历史 fallback，静默失真；
2. 更新 `generation_model_config` 的 `model_id` 并递增 `version`；
3. 生成侧容器不需要重启：客户端每次构造时读库；
4. 验收看 `llm_usage.model` 是否出现新值，以及 `/ops` 的「调用时快照」行数是否在涨。

## 4. 换密钥或换供应商

SSH 到目标机，改 `infra/compose/.env` 的 `LLM_BASE_URL` / `LLM_API_KEY`，重建
`ai-service`、`pipeline`、`scheduler`。这是 ADR-0032 当初想消灭的流程，ADR-0033 明确接受了
它回来 —— 换密钥是低频动作，不值得一个常驻的写入面。

默认 `LLM_API_PROTOCOL=chat_completions`，保留原有配置，例如 DeepSeek 基础 URL
`https://api.deepseek.com`。MiniMax 官方协议新增以下可选值；填基础地址，不附加完整资源路径：

| `LLM_API_PROTOCOL` | 中国区基础地址 | 客户端追加 |
|---|---|---|
| `chat_completions` | `https://api.minimax.cn/v1` | `/chat/completions` |
| `anthropic_messages` | `https://api.minimax.cn/anthropic` | `/v1/messages` |
| `openai_responses` | `https://api.minimax.cn/v1` | `/responses` |

MiniMax 另接受同路径的官方 `api.minimaxi.com` 或 `api.minimax.io`。新协议不允许自定义中转
地址或跟随重定向；更换协议必须重建使用该环境配置的生成侧容器。模型选择仍以 PostgreSQL 为准；
新增型号及价目另行审核，不会因设置协议自动登记。先用单独的获准凭据与合成提示验证 JSON
和 SSE，未验收前不要切生产。凭据不进 Git 或 Actions 日志。
详见 [ADR-0039](../adr/0039-opt-in-minimax-generation-protocols.md)；任意中转站依然不在范围内。

## 5. 推理模型：`<think>` 会被剥掉

切到推理模型（MiniMax-M3、DeepSeek-R1、QwQ、GLM-Z1 一类）时，正文可能长这样：

```
<think>The user wants a one-sentence summary...</think>

{"summary":"..."}
```

`response_format: {"type": "json_object"}` **压不住它**——2026-08-29 用 MiniMax 官方端点实测，
`finish_reason: stop`，正文仍带前缀。本仓库每个结构化调用点都以 `model_validate_json` 或
`json.loads` 收尾，所以这会让八个调用点全部失败。

`LlmClient` 因此在两处剥离：非流式在 `_complete` 的出口，流式在 `stream_summarize` 用一个
跨 delta 的状态机（开标签经常被切成 `<thi` + `nk>`）。剥离**锚定在响应开头**——一篇讲推理
模型的文章，其摘要里可以合法出现字面量 `<think>`，全局剥离会静默改坏字段。

未闭合的开标签（token 烧完了）返回空串而不是那段推理文本：响应里本来就没有答案，让调用方
按「模型没给出答案」降级，比给它一段过不了校验的散文更诚实。

## 6. `LLM_CREDENTIAL_MASTER_KEY`

它现在是一把**没有写入方**的密钥：AES-256-GCM 信封的解密路径还在，但没有代码再往
`credential_ciphertext` 写。保留声明与 preflight 长度检查，是因为该列理论上可能持有历史密文；
生产当前没有。

它缺失时**不影响运行**——生成侧走的是环境变量回落路径。这跟 ADR-0032 时代不一样，那时候
缺失会让保存按钮 503、pipeline 静默失败。

## 7. 排查入口

| 症状 | 先看哪里 |
|---|---|
| 不确定线上跑的什么模型 | `llm_usage` 的 `model` 列，不是 `.env` |
| 富集/报告静默不产出 | `llm_usage` 的 `succeeded = false` 行与 `attempts` |
| 换了模型但没生效 | `generation_model_config.model_id` 是否真的改了；`generation_model_catalog` 里该型号是否 `enabled` |
| `/ops` 成本突然全变「历史 fallback」 | 新型号在 catalog 里缺价目列 |
| 回答里出现 `<think>` | 剥离只处理响应开头；若模型把它放在中间，需要在 `llm.py` 补规则并加测试 |
| 401 / 403 | `LLM_API_KEY` 与 `LLM_BASE_URL` 是否属于同一家 |

## MiniMax 主用与 DeepSeek 备用

在 MiniMax 官方端点已通过结构化和流式隔离验收后，使用部署环境中的
`LLM_DEEPSEEK_FALLBACK_API_KEY` 启用 DeepSeek 备用。备用模型默认是
`deepseek-v4-flash`，也可用 `LLM_DEEPSEEK_FALLBACK_MODEL` 选择模型目录中启用的 DeepSeek 模型。
配置传入 AI Service、scheduler 和 pipeline；部署前用 DeepSeek 余额接口确认备用可用。
额度耗尽及恢复条件见 [ADR-0040](../adr/0040-generation-failover-to-deepseek.md)。
将备用密钥留空可恢复单供应商模式。


### 备用调用预算

[ADR-0041](../adr/0041-deepseek-standby-budget.md) 规定两类备用日额度，时区为北京时间。

| 环境变量 | 默认值 | 用途 |
|---|---:|---|
| `LLM_DEEPSEEK_FALLBACK_ANSWER_DAILY_REQUESTS` | 10 | 在线回答及必要的数值审计调用 |
| `LLM_DEEPSEEK_FALLBACK_REPORT_DAILY_REQUESTS` | 2 | 尚未发布的到期日报 |

设置为 0 关闭对应类型的备用。每次备用发送前原子记账，失败或超时的请求仍占用次数。
配置数值限制的是请求数，实际 token 和计价仍从 `llm_usage` 核对。部署前应由 Flyway 应用 V028；
生产的预算表不可访问时，生成侧保守地停用付费备用。排查余量可只读查看
`llm_standby_daily_budget` 的 `budget_date`、`purpose` 和 `used_requests`。

MiniMax 冷却期间，结构化、精选推荐和已发布报告的刷新延后，采集、切块和向量索引继续。
到期日报取不到额度时走确定性摘要及原发布门禁。冷却结束后仍由下一次真实任务统一探测 MiniMax。

### 只读核验

1. 在服务器核对仓库的 `git rev-parse HEAD` 和运行容器的镜像标签。公开运行状态见
   [运行状态](https://aihotradar.online/ops)，部署记录见 [生产基线](../status/current/production-baseline.md)。
2. 从 PostgreSQL 的 `generation_model_config` 确认默认模型和版本，再按切换时间核对实际用量。
   下面以 2026-12-07 的切换为例，后续核验时替换时间。

   ```sql
   BEGIN READ ONLY;
   SELECT operation, model,
          count(*) FILTER (WHERE succeeded) AS succeeded_count,
          count(*) FILTER (WHERE NOT succeeded) AS failed_count,
          max(created_at) AS last_used_at
   FROM llm_usage
   WHERE created_at >= TIMESTAMPTZ '2026-12-07 02:11:34+08'
   GROUP BY operation, model
   ORDER BY operation, model;
   COMMIT;
   ```

3. 用 `content_item.model_name`、`selection_record.reason_model`、`report.model_name`
   和问答引用交叉核对产物。要确认生产真正触发主备切换，还需在同一运行窗口核对
   MiniMax 的可切换失败、DeepSeek 成功以及恢复后的 MiniMax 成功。隔离测试结果单独记录。

### 回滚

- **仅恢复 DeepSeek 单供应商**：可继续使用现有镜像。用受控配置恢复官方 DeepSeek 地址、
  主用凭据与 `chat_completions` 协议，将 PostgreSQL 默认模型切回 `deepseek-v4-flash` 并递增配置版本。
  重建 AI Service、Pipeline 和 Scheduler 后检查新调用的实际模型。
- **同时回退应用镜像**：本次上线前的版本为
  `80875be37d8c62359881cdbda9736902e0cfa08c`，对应三张镜像已在生产服务器核对存在。
  先确认该版本与当前 Flyway 版本兼容，准备上一步的 DeepSeek 单供应商配置。将服务器 checkout
  和 `IMAGE_TAG` 配对到目标 SHA，再按 [部署与回滚手册](14-deployment-security-ops.md)
  通过 [部署脚本](../../infra/scripts/deploy-production.sh)发布。
- 回滚后用 [生产 smoke 脚本](../../infra/scripts/smoke-production.sh)检查应用，
  再抽查 `llm_usage`、已发布报告和可回跳的问答引用。凭据通过服务器受控配置恢复。
