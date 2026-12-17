# 05｜API 与内部任务契约

文档 ID：`AHR-API-500`

## 1. 公共约定

- Base path：`/api/v1`；
- JSON 字段使用 `camelCase`，数据库使用 `snake_case`；
- 时间为带 `Z` 或 offset 的 ISO 8601；
- 列表使用 cursor，不使用深 offset；
- 每个响应返回 `X-Request-Id`；
- 缓存读接口返回 `ETag`，支持 `If-None-Match` 和 304；
- 429 必须返回 `Retry-After`；
- 错误使用 `application/problem+json`。

错误示例：

```json
{
  "type": "https://aihotradar.example/problems/invalid-time-range",
  "title": "Invalid time range",
  "status": 400,
  "detail": "from must be earlier than to",
  "instance": "/api/v1/items",
  "requestId": "req_01...",
  "errors": [{"field":"from","code":"range.invalid"}]
}
```

## 2. 只读内容 API

| Method | Path | 说明 |
|---|---|---|
| GET | `/selected` | 精选游标列表 |
| GET | `/items` | 全部动态与过滤 |
| GET | `/items/{idOrSlug}` | 资讯详情 |
| GET | `/stories` | 热点事件列表 |
| GET | `/stories/{idOrSlug}` | 事件详情与时间线 |
| GET | `/topics` | 主题目录 |
| GET | `/topics/{slug}` | 主题详情 |
| GET | `/reports/latest?period=daily` | 最新报告 |
| GET | `/reports/{period}/{key}` | 指定报告 |
| GET | `/search` | 关键词/过滤搜索 |
| GET | `/sources/public` | 公开信源说明 |

事件详情接受已合并事件的旧 slug，按原主条目定位当前事件。响应中的 `story.slug`
和时间线均来自当前公开事件。无法定位或未达到公开条件时返回 404，不按标题近似匹配。

报告详情的 `sections[].items[].storySlug` 仅指向满足公开事件详情条件的时间线。
未关联或未达到公开条件时该字段为空，仍保留条目和 `canonicalUrl`。
`stats.stories` 按关联事件去重，未关联的条目分别计数，与可点击链接数无关。

`GET /items` 参数：`cursor,limit<=50,from,to,company,product,topic,type,sourceTier,source,language,primaryOnly,storyOnly,q,sort`。

列表 envelope：

```json
{
  "data": [],
  "page": {"nextCursor":"opaque|null","hasMore":false},
  "meta": {"requestId":"req_...","generatedAt":"2026-07-31T00:00:00Z"}
}
```

Cursor 必须签名或不可推断，并包含排序锚点与过滤 hash；过滤条件变化时旧 cursor 返回 400。

## 3. 增量同步

| Method | Path | 说明 |
|---|---|---|
| GET | `/sync/selected/snapshot` | 首次完整快照 |
| GET | `/sync/selected/changes?cursor=` | 新增、更新、撤选/删除 |

Change：

```json
{
  "op":"upsert|remove",
  "entityType":"item|story",
  "id":"uuid",
  "version":12,
  "changedAt":"ISO-8601",
  "payload":{}
}
```

客户端只有持久化新 cursor 后才视为同步成功；服务端至少保留 30 天 change log，过期 cursor 返回 410 并要求重新 snapshot。

## 4. RAG API

### 问答首页推荐与流式进度

Web 的 `GET /api/ask?starters=1` 转发到 AI Service 的 `GET /rag/starters`。可同时提供
`timeFrom`、`timeTo` 北京日期，包含首末日，默认最近七个自然日。返回 `starters` 数组，
每项仅含 `question`、`category`、`source`、`publishedOn`。仅使用已发布且当前正文通过门禁、
有活动向量段落的内容。推荐不创建问答。空数组和读取失败分别展示。

`/rag/ask/stream` 在已有 SSE `stage` 事件中以 `started` 标记准备、检索、生成、数字核验和
引用核验的开始。数字核验重试时携带 `attempt=2`，完成后返回 `status` 和 `ms`，未触发时只发 `skipped`。
缓存复用、提前拒答和特殊分支只显示实际执行的阶段。`delta` 仅为草稿，只有 `answer` 可作正式结果。

### POST `/rag/queries`

```json
{
  "question":"最近七天 OpenAI 有什么重要更新？",
  "conversationId":"uuid|null",
  "timezone":"Asia/Shanghai",
  "answerFormat":"brief",
  "filters":{"sourceTiers":["primary","authoritative_secondary"]}
}
```

返回 202：`queryId,conversationId,status,streamUrl`。SSE 事件：

```text
event: plan       data: {retrievalPlanSummary}
event: retrieval  data: {storyCount,evidenceCount,degradedChannels}
event: delta      data: {text}
event: citation   data: {number,title,url,publishedAt,sourceTier}
event: done       data: {answerId,metrics}
event: error      data: {problem}
```

服务端必须在发送 `citation` 前从数据库解析 passage ID，不转发模型伪造 URL。取消连接应尝试取消下游生成并记录 `client_cancelled`。

### GET `/rag/answers/{id}`

返回最终回答、解析时间范围、引用、限制、检索时间和生成版本；不公开模型隐藏思维过程。

问答的 `plan.time_range.from` 和 `to` 是含时区的检索边界，含开始时刻，截止时刻不含。
`calendar.from` 和 `calendar.to` 是实际覆盖的首末日期，供整日选择器使用。
`calendar.text` 给出同一范围的显示文本，非整日窗口保留时分。
手工提交的 `timeFrom` 和 `timeTo` 包含两天各自的整日。
引用分别返回源站的 `publishedAt` 和本站首次收录的 `observedAt`。源站日期未知时，按收录时间检索并标明收录日期。

多实体追问需要确认对象时，返回 `kind: "clarification"`、空引用和澄清文字。
该轮可以保存已解析的时间范围供下一轮沿用，在用户确认对象前不执行检索。

## 5. 管理 API

所有 `/admin/**` 需要 RBAC + CSRF/同源保护：

- `GET/PATCH /admin/sources/{id}`；
- `GET /admin/sources/summary`：返回当前环境 PostgreSQL 中的登记/启用/关闭数、配置版本和数据更新时间；
- `GET /admin/operations/overview`：返回同一数据库快照中的采集、日报和问答概览。采集按最近一小时内结束的调度轮询统计；日报仅取最新一期已发布记录；问答只返回最近已完成轮次的结果、模型及缓存复用标记。备份字段读取独立校验进程提供的最近备份时间和 SHA‑256 状态，观测过期或不可用时返回 null；
- `GET /admin/operations/rag-profile`：通过现有管理读权限查询 AI Service 主用问答配置的版本元数据，缺失字段返回 null。运行配置读失败返回 503；
- `GET /admin/operations/models`：返回主备配置、近 30 天最近生成的已发布问答和最近一次缓存复用，以及非缓存计时轮次的耗时与样本量；
- `GET /admin/operations/sources`：在同一只读快照中返回所有登记信源的配置、实际启停、运行状态和最近已结束的调度轮询。轮询的入库计数包含更新。近 24 小时全文门禁按信源与尝试时间独立统计，包含手动和调度记录；
- `POST /admin/sources/{id}/run`；
- `GET /admin/jobs`；
- `POST /admin/jobs/{id}/retry`；
- `POST /admin/stories/merge`；
- `POST /admin/stories/{id}/split`；
- `PATCH /admin/items/{id}`；
- `POST /admin/reports/{id}/publish`；
- `POST /admin/deliveries/test`。

所有变更请求要求 `Idempotency-Key`；合并/拆分等冲突敏感操作要求 `If-Match` 版本。

## 6. Java ↔ Python 内部契约

内部 API 使用 `/internal/v1`，mTLS 或内网 token；只传标识和版本。

`GET /internal/v1/rag/profile` 使用内网 Bearer 令牌，输出与管理接口相同的配置元数据，
仅用于和冻结评测记录比对。字段由运行中的 AI Service 产生，构建提交来自镜像打包时的 Git SHA。

`GET /internal/v1/rag/model-operations` 沿用内网 Bearer 令牌。读出的主备用于与最近生成记录比对，
只有模型名与配置版本匹配时才归因。缓存复用保留原答案模型，复制的原耗时不进入新计时统计。

要核对一份新评测，使用固定 AI Service 镜像生成主集生成、主集召回、专项召回三份记录。
评测摘要从三份原始记录提取共同的发布版本和检索配置，旧记录缺字段时保留为 null。

内部任务消息：

```json
{
  "taskId":"uuid",
  "taskType":"FETCH|PARSE|ENRICH|CLUSTER|EMBED|RAG",
  "aggregateId":"uuid",
  "inputVersion":7,
  "traceId":"string",
  "deadlineAt":"ISO-8601"
}
```

结果只能更新与 `inputVersion` 对应的聚合；过期结果返回 409 并标记 `STALE_RESULT`。契约先写 JSON Schema/OpenAPI，再生成 Java DTO 与 Pydantic Model；禁止两端手工维护不同枚举。

## 7. 限流建议

| 路由 | 匿名 | 登录用户 | 管理员 |
|---|---:|---:|---:|
| 内容读 | 120/min/IP | 300/min/user | 600/min |
| 搜索 | 30/min/IP | 90/min/user | 180/min |
| RAG | 3/min、20/day | 10/min、100/day | 配额制 |
| 管理变更 | 禁止 | 禁止 | 60/min |

阈值配置化；搜索引擎爬虫与可信同步客户端使用独立策略，不以 User-Agent 单独放行。
