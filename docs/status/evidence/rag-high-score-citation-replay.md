# TASK-M4-011｜高分错引离线对照

回放日期 2026-12-08，基线 `56877e8`，回放标识 `TASK-M4-011-20261208`。
固定检索命中、原始段落、中文草稿、数值审计返回值和重排分，经过实际问答服务发布链路。
按最终正文与实际引用段落人工标注支持关系；模型相关分不参与验收判定。

| 类型 | 充分原文与正确草稿 | 固定高分错引 | 修复后 |
|---|---|---|---|
| 版本错配 | Java SDK v4.119.0 发布说明含按完成窗口统计用量与费用 | 同仓库 v4.112.0 仅提到自动工具执行 | 目标版正常作答，错版本组拒答 |
| 同页错段 | Python SDK v2.9.0 有说明压缩接口的段落 | 流关闭修复位于同一发布页，打分高于正确段落 | 可见的同页原文支持时重指该段；只有流关闭段落时拒答 |
| 数值关系 | Opus 缓存读取由每百万 token 0.50 美元降至 0.20 美元，降幅 60% | 同一个官方价表和同一组数字，草稿用新价格作分母，错称下降 150% | 60% 正常引用；150% 经既有有界审计后仍不通过，拒答 |

原文入口：[Java SDK v4.119.0](https://github.com/openai/openai-java/releases/tag/v4.119.0)、
[Java SDK v4.112.0](https://github.com/openai/openai-java/releases/tag/v4.112.0)、
[Python SDK v2.9.0](https://github.com/openai/openai-python/releases/tag/v2.9.0)、
[Anthropic Opus 5.5](https://www.anthropic.com/claude-opus-5-5#pricing)。

| 指标 | 基线 | 修复后 |
|---|---:|---:|
| 三个故意错引或错算的草稿发布出去（漏拦） | 3 / 3 | 0 / 3 |
| 三个可答对照被拒答（误拒） | 0 / 3 | 0 / 3 |
| 三个可答对照引用到支持段落 | 2 / 3 | 3 / 3 |

另外回放了两句共用引用编号的情况。系统移除了错误的接口句，保留流关闭修复及其引用，
并同步更新引用卡片中的论断。此用例单列。2026-09-24 发布归档的 89 份已答正文对比新旧
有序价格规则，未发现新增拒绝。该归档对比只重放算式校验，沿用原发布快照。

在 `apps/ai-service` 运行：

```bash
python -m pytest -q tests/test_rag_evidence_abstention.py tests/test_rag_answer.py tests/test_rag_support.py tests/test_rag_anchor.py tests/test_rag_exact_release.py tests/test_rag_sentence_support.py tests/test_refusal_cause.py tests/test_rag_cache.py
```

这组测试覆盖可直接核对的标签、路径和有序价格关系。真实模型输出、通用语义支持、多段联合证据和
价格单位仍需更大的冻结评测集。本轮未调用线上模型、更新发布快照或部署服务。
