# ADR-0039：MiniMax 官方生成端点与可选协议

- 状态：提议；生产启用前须完成授权凭据实测
- 日期：2026-12-07
- 关联：[ADR-0027](0027-deepseek-generation-model-selection-is-database-backed.md)、
  [ADR-0032](0032-generation-provider-credentials-are-database-backed.md)、
  [ADR-0033](0033-generation-console-removed-model-stays-database-backed.md)

本 ADR 界定协议接入。后续可选的主备切换由 [ADR-0040](0040-generation-failover-to-deepseek.md) 定义。

## 决策

- `LLM_API_PROTOCOL` 仅由部署者配置，默认 `chat_completions`。新增 `anthropic_messages`
  和 `openai_responses`，本阶段仅允许 MiniMax 官方 HTTPS 端点；禁止自定义头、路径探测、
  跟随重定向和后台 UI 写入。已部署的默认客户端保持原有端点配置语义。
- 请求地址填协议对应的基础 URL，而非完整资源路径。非默认协议只接受 `api.minimax.cn`、
  `api.minimaxi.com` 或 `api.minimax.io`，Messages 固定 `/anthropic` + `/v1/messages`；
  Responses 固定 `/v1` + `/responses`。两者使用 MiniMax 文档规定的 Bearer 鉴权。
- 同一部署继续只用一个当前生成模型；数据库仍控制运行中的模型与价目，凭据读路径不变。
  不添加数据库迁移、模型目录条目、自动回退、第三方中转、Gemini、工具调用或公共 API。
- 由客户端归一化可见正文、Token 用量与结束状态；不透传思考块或供应商错误正文。
  新协议不把 HTTP 200、空响应、截断或非正常终止视为成功。对于不能确认支持原生 JSON 模式
  的 MiniMax 协议，由提示词约束输出，现有业务 Schema 仍负责校验。
- 进入发布前先用合成提示验证授权凭据、结构化与流式，再审核模型目录和价目上线方案。
  测试不通过只保留原部署设置。未合并分支不能改变生产；若以后启用失败，通过已知原配置
  整组恢复基地址、凭据、协议和模型，不能只恢复其中一个字段。

官方参考：[Chat Completions](https://platform.minimax.cn/docs/api-reference/text-chat-openai)、
[Messages](https://platform.minimax.cn/docs/api-reference/text-chat-anthropic)、
[Responses](https://platform.minimax.cn/docs/api-reference/responses-create)。
