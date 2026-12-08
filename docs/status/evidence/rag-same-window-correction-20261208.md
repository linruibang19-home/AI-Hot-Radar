# TASK-M4-016｜同窗内的通知更正核验

将[旧通知存档和官方更正](../../../data/golden/frozen-citations/2026-12-08-same-window-correction.yaml)
放入同一个北京时间七天窗口，范围为 2026-11-19 11:00（含）至 2026-11-26 11:00（不含）。
旧文档在 11 月 24 日已观察到，写明 2027-01-06。更正在 11 月 25 日已观察到，明确将截止日改到
2026-12-15。两者的存档观察时间用来验证回放窗口。回放以固定候选和草稿执行实际问答服务，
保留原文和引用锚点；省去线上检索和模型调用。

- [更正前的原文存档](https://spybara.com/openai/api/history/docs/en/2026-11-23-2358..2026-11-24-0902/deprecations/#update-to-open-ai-s-self-serve-fine-tuning)
- [官方更正原文](https://developers.openai.com/api/docs/deprecations#update-to-openais-self-serve-fine-tuning)

| 判定 | 基线 1b9d947 | 修复后 |
|---|---:|---:|
| 当前问句误用旧通知 | 4 / 6 | 0 / 6 |
| 更正前的可答问句误引新版 | 1 / 1 | 0 / 1 |
| 证据不足时正确拒答 | 0 / 3 | 3 / 3 |
| 有充分证据时误拒 | 0 / 5 | 0 / 5 |
| 有充分证据时日期和原文均正确 | 2 / 5 | 5 / 5 |

八条内容回放覆盖排序偏向旧通知、同一 Story 折叠、询问更正前、只有两个冲突日期而缺少替代说明、
只留旧版存档、只留更正，以及单独官方现行截止日。另用同一窗口测试当前和更正前问句的语义缓存键。

当前实现只处理明确的 OpenAI 自助微调截止日问句及已识别的原文表述。未测其他政策、任意日期的
有效性切换，以及发布数据中历史版本的召回覆盖。

在 `apps/ai-service` 复跑：

```powershell
py -3.12 -X utf8 -m pytest -qs tests/test_rag_freshness.py -k same_window
py -3.12 -X utf8 -m pytest -q
```

同窗专项 9 项通过，其中 8 项内容回放、1 项缓存隔离。AI 服务全量 1,287 项通过、2 项跳过。
