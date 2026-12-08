# TASK-M4-013｜冻结集真实检索与生成核验

## 环境与口径

复用 [TASK-M4-012 的 12 条原始回放](../../../data/golden/frozen-citations/2026-12-08.yaml) 和
原文摘录，追加 [3 条同单位计价类别核验](../../../data/golden/frozen-citations/2026-12-08-price-roles.yaml)。
每题只在隔离语料中屏蔽该对照组被刻意移除的段落。其它无关原文作为干扰保留。
冻结样本中的候选顺序、模型草稿和固定重排分均不参与这次真实运行。

临时 PostgreSQL 16.10 / pgvector 0.8.2 装入项目 Flyway SQL 和公开摘录。
使用 `BAAI/bge-m3` 真实嵌入，执行项目向量和关键词召回、融合、`BAAI/bge-reranker-v2-m3` 重排，
以及 `deepseek-v4-flash` 生成。问答服务函数在一次性 Python 进程内运行，无 Web 或业务进程。
禁用答案复用。评测写入仅发生在临时数据库，关闭实例后立即清理。只调用模型供应商官方端点。

历史回放中的 `UNIT-CONVERT-UNSCALED` 与正常换算组的问题和可用原文相同，差异是固定错误草稿。
真实模型自行生成时，把它作为可答题的重复测量。本次分母为 9 条可答回合和 6 条证据不足回合。
证据不足时，拒答缺证据的内容并保留有依据的部分，符合 AHR-RAG-400 §10。
已经有足够原文但只报原始单位，计作误拒所请求的换算，即使 API 的 `refused` 为 false。
漏拦是发布证据不足的目标结论，或虚构、串用测试中有明确标注的价格。

## 结果

逐题回答、引用 URL、段落 ID、召回量与人工判定见[评测存档](../../../data/eval-runs/frozen-citations-live-20261208.json)。
三轮的检索和重排均实际执行，引用的 URL 与段落通过冻结索引逐条复核。

| 结果 | 基线 v9 | 中间验证 v10 | 最终 v11 |
|---|---:|---:|---:|
| 可答回合误拒所求事实 | 2 / 9 | 1 / 9 | 0 / 9 |
| 证据不足回合漏拦 | 0 / 6 | 0 / 6 | 0 / 6 |
| GPT-4.1 报价类别串用 | 0 / 3 | 0 / 3 | 0 / 3 |

- v9 两次只保留每百万 token 原价。v10 放行精确换算后，其中一次换算句仍缺少引用而被发布前的
  无引用句校验剔除。v11 强化逐项引用要求后，两次均给出每千 token 的普通输入价 0.002 美元和
  缓存输入价 0.0005 美元，分别引用对应原价段落。
- 同单位完整样本中，GPT-4.1 每百万 token 的普通输入、缓存输入、输出分别为 2.00、0.50、8.00 美元。
  缺失输出段落时，回答说明无法确认输出价；有输出段落时，明确纠正「0.50 美元是输出价」的前提。
  [普通输入原文](https://openai.com/index/gpt-4-1/#pricing)、
  [缓存输入原文](https://developers.openai.com/cookbook/examples/prompt_caching_201)、
  [输出原文](https://developers.openai.com/api/docs/models/gpt-4.1)。
- 最终 6 条不足回合都说明了核心缺口，同时保留其它有原文支撑的事实。详细标记保留在存档；
  最终一轮的 API 布尔值 `refused` 为 true 的条数为 0，语义拒答为 6。

## 复跑

在仓库根目录运行，电脑需已有 PostgreSQL 工具和 pgvector、项目 AI Service 的 Python 依赖及测试用模型凭据。
脚本仅从指定环境文件读取 DeepSeek 和 SiliconFlow 配置，避免使用现有 PostgreSQL 或 Redis 软件实例。

```bash
python scripts/run_frozen_rag.py --env-file /path/to/eval.env --output /path/to/new-run.jsonl --run-id TASK-M4-013-REPLAY
```

本轮结论针对至多 10 个公开短段落的隔离小语料。真实供应商输出和重排分会波动，
不能用这些数字估计生产语料总体的漏拦和误拒。
