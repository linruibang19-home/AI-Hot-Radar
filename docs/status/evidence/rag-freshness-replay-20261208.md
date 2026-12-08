# TASK-M4-015｜时效性离线回放

复用 OpenAI 自助微调的三条原文摘录作为[冻结样本](../../../data/golden/frozen-citations/2026-12-08-freshness.yaml)。
旧文档的截止日期是 2027-01-06，随后官方文档更正为 2026-12-15。历史问句另用 GPT-4o 自助微调
上线指引中的基础模型。旧版原文由第三方存档保全，链接直接跳到历史文档相应章节。
两版截止日公告的样本元数据仅填写存档所证实的观察时间。2026-11-25 的观察时间用于给更正版分配
检索窗口，不视为 OpenAI 官方公布的准确发布日期。上线指引有明确发布日期，测试中人为给予较晚的收录时间。

- [旧版文档存档](https://spybara.com/openai/api/history/docs/en/2026-11-05-2300..2026-11-06-0901/deprecations/#update-to-open-ai-s-self-serve-fine-tuning)
- [官方文档更正](https://developers.openai.com/api/docs/deprecations#update-to-openais-self-serve-fine-tuning)
- [历史版本上线指引](https://openai.com/index/gpt-4o-fine-tuning/#getting-started)

| 判定 | 基线 5a143a5 | 修复后 |
|---|---:|---:|
| 带日期限制的问句误用窗口之前的证据 | 6 / 8 | 0 / 8 |
| 带日期限制的问句误用窗口之后的证据 | 1 / 8 | 0 / 8 |
| 证据不足时正确拒答 | 1 / 5 | 5 / 5 |
| 有证据时误拒 | 0 / 5 | 0 / 5 |
| 有证据时答案和原文关联正确 | 2 / 5 | 5 / 5 |

十条回放覆盖现在、指定日、历史版本和手选日优先。基线在三个可答回合给了错误答案，因此
误拒计数不能代替证据正确率。修复后有证据的五条回放均检查了原句、URL、段落和日期元数据；
仅有过期公告、最近才收录的旧文档、指定日无文档或缺少历史版本原文时均拒答。

回放固定问答时间和模型草稿，在 SQL 检索边界注入按原有日期规则过滤的候选。实际运行问句计划、
三路检索编排、融合、证据选择和引用发布。此回放未测生产库检索质量或真实模型的随机输出，
也未解决旧通知和更正同处一个窗口时的冲突。

在 `apps/ai-service` 运行：

```powershell
py -3.12 -X utf8 -m pytest -qs tests/test_rag_freshness.py
py -3.12 -X utf8 -m pytest -q
```

专项 10 项通过；AI 服务全量 1,278 项通过、2 项跳过。
