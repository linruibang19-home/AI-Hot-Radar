# ADR-0040：MiniMax 生成限额与故障时切换到 DeepSeek

- 状态：提议
- 日期：2026-12-07
- 关联：[ADR-0027](0027-deepseek-generation-model-selection-is-database-backed.md)、[ADR-0033](0033-generation-console-removed-model-stays-database-backed.md)、[ADR-0039](0039-opt-in-minimax-generation-protocols.md)

## 决策

- 部署仍由 PostgreSQL 保存一个默认生成模型及其价目。仅当默认端点是 MiniMax 官方 HTTPS、并且部署者配置了 `LLM_DEEPSEEK_FALLBACK_API_KEY` 时启用主备。备用固定使用官方 DeepSeek Chat Completions，默认模型为 `deepseek-v4-flash`。可由 `LLM_DEEPSEEK_FALLBACK_MODEL` 选择 PostgreSQL 模型目录中的启用条目。
- 只有明确的供应商额度、限流和短暂不可用错误可触发单次备用调用。请求校验、鉴权、内容策略拒绝和业务 schema 失败保留原有处理。每次生成最多发起一次主用和一次备用请求。已输出可见数据的流保持同一供应商。
- Redis 保存短期冷却和恢复探测租约。优先遵循可信的 `Retry-After`。未提供时，额度错误在 5 分钟后探测，速率限制为 60 秒，短暂故障为 30 秒。冷却结束后只允许一个请求探测，成功后后续请求重新优先走 MiniMax。Redis 不可用时保留有界的进程内冷却，业务事实仍在 PostgreSQL。
- 生成结果及用量按实际供应商模型及对应价目快照归因。主备失败分开记录，模型输出仍通过既有校验。Embedding、重排、证据绑定及发布门继续走现有链路。
- 备用凭据缺省时保留原单供应商路径。启用前需用隔离验证覆盖 MiniMax 限额、备用成功、并发冷却恢复、流式中断和双方不可用，并确认备用 Key 的可用余额。

官方参考：[MiniMax 错误码](https://platform.minimax.cn/docs/api-reference/errorcode)、[MiniMax 额度窗口](https://platform.minimax.cn/docs/m-plan/faq)、[DeepSeek 余额接口](https://api-docs.deepseek.com/api/get-user-balance/)。
