# DeepSeek 现行模型报价离线验收

2026-12-09 · TASK-M4-021

问题固定为「DeepSeek 最新模型有哪些？价格呢？」。缺价目组保留官方模型和更新说明，
以及线上曾引用的旧款 V4 Flash 报价。正例使用官网美元费率和中文费率的表项，不产生在线模型调用。
[线上复现记录](https://aihotradar.online/ask/388d4a59-45dc-438d-bcb9-b7248c03df1c) ·
[官方美元价目](https://api-docs.deepseek.com/quick_start/pricing/) ·
[官方中文价目](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)

| 条件 | 结果 |
|---|---|
| 对照组关闭新现价规则 | 旧版费率进入回答，并被当作现价问题的补充。 |
| 缺价目，有旧报价 | 保留两种模型的引用。旧报价不进入正文，明确提示无法确认现行费率。 |
| 有官方美元价目 | 正确保留 2 个模型 × 2 个时段 × 3 个计价类别，共 12 项，逐行引用官方价目原文。 |
| 有官方中文价目 | 正确保留 12 项人民币费率及官网原段落引用。 |
| 明确查询历史报价 | 保留历史费率和旧文引用。 |

正例同时注入错模型、错时段、错类别、错尺度、错产品和旧费率混引。缺价目组也混入省略币种的旧数字。
三组均未误拒，也未发布对抗报价。关闭规则的对照以及美元有价目、缺价目回放还通过了临时 PostgreSQL/pgvector；
使用固定向量、候选重排和模型草稿，实际从数据库加载并发布引用原文。

复验命令：

```powershell
py -3.12 -X utf8 -m pytest apps/ai-service/tests/test_rag_current_pricing.py apps/ai-service/tests/test_rag_frozen_citations.py -q
```

现价规则只处理 DeepSeek 模型 API 费率。官方文档中的费率必须进入最终可引用段落；
本文的价目快照只用于验收。
