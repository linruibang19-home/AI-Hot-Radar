# TASK-M4-010｜弱相关证据离线对照

回放日期 2026-12-08，基线 `41cc442`。复用问答服务的证据选择、引用绑定、支持度过滤、
锚点选择和最终发布检查。候选、模型草稿和重排打分固定，回放无需运行服务或连接数据库。
原文与结论的支持关系由人工逐段核对，测试检查每个句子—引用对的段落、原文 URL 和正文摘录。

| 中文问题 | 支持段落 | 弱相关段落 | 基线 | 修复后 |
|---|---|---|---|---|
| Java SDK v4.119.0 以什么维度统计 Completions 用量和费用 | 发布说明里的分组统计条目 | v4.112.0 的自动工具运行条目 | 可答组引用正确，弱证据组引用错版本 | 可答组引用正确，弱证据组拒答 |
| Python SDK v2.9.0 的 Responses 压缩接口是什么 | 同一发布说明里的接口条目，位于命中分块旁 | 同页的流关闭修复条目 | 可答组引用移到支持段落，弱证据组引用错段落 | 可答组引用移到支持段落，弱证据组拒答 |

样本来源：[Java v4.119.0](https://github.com/openai/openai-java/releases/tag/v4.119.0)、
[Java v4.112.0](https://github.com/openai/openai-java/releases/tag/v4.112.0)、
[Python v2.9.0](https://github.com/openai/openai-python/releases/tag/v2.9.0)。

| 指标 | 基线 | 修复后 |
|---|---:|---:|
| 可答题误拒 | 0 / 2 | 0 / 2 |
| 仅有弱相关证据时正确拒答 | 0 / 2 | 2 / 2 |
| 已发布的句子—引用对中，引用不支持结论 | 2 / 4 | 0 / 2 |

两条弱相关草稿均给出相同的事实断言，固定支持度为 0.12。此前门禁保留最后一条引用，修复后
两条都归因为 `all_citations_unsupported`。模型自行拒答的单独用例保留 `model_declined`。
另外注入一次有原文却拒答，以及一次把弱相关段落错打高分。两个诊断样本分别命中误拒和引用不支持，
单列且不计入表格。后一个诊断暴露当前重排高分仍可能放行错误引用，后续需用独立判据复核。

在 `apps/ai-service` 运行：

```bash
python -m pytest -q tests/test_rag_evidence_abstention.py tests/test_rag_support.py tests/test_refusal_cause.py tests/test_rag_anchor.py tests/test_rag_cache.py
```

本轮结果只适用于固定草稿和固定分数的回放。真实生成、重排分数和新的站内语料仍需在独立发布评估中验证。
