# TASK-M4-017｜GitHub runner 公告更正回放

GitHub 于 2026-06-12 公布普通 Enterprise Cloud 的自托管 runner 最低版本要求将于 2026-09-25 全面执行。
2026-09-28 的更正公告链接原公告，并明确新的全面执行日为 2026-09-29。公告还提到 09-28 的变更发布日，
原公告另列 Data Residency 的 07-31 执行日。两个日期均作为回放的干扰信息。

- [GitHub 原公告的执行时间表](https://github.blog/changelog/2026-06-12-github-actions-minimum-version-enforcement-timeline-for-self-hosted-runners/#enforcement-timeline)
- [GitHub 官方更正](https://blog.github.com/changelog/2026-09-28-self-hosted-runner-version-enforcement-date-has-moved/)
- [冻结样本](../../../data/golden/frozen-citations/2026-12-08-github-runner-correction.yaml)

提问时间固定为北京时间 2026-09-29 12:00，三个检索通道均使用从 2026-06-01 12:00（含）开始的
120 天窗口。公告按来源给出的发布日进入窗口；测试用该日的 UTC 零点序列化，没有推断具体发布时刻。
候选与模型草稿固定，问题规划、事件折叠、证据选择、拒答和引用发布实际运行。

| 判定 | 基线 c5f9f85 | 修复后 |
|---|---:|---:|
| 普通 Enterprise Cloud 当前问句误用旧公告 | 3 / 5 | 0 / 5 |
| 更正前的可答问句误引新版 | 1 / 1 | 0 / 1 |
| 普通 Enterprise Cloud 问句误引 Data Residency 对照 | 1 / 1 | 0 / 1 |
| 证据不足时正确拒答 | 0 / 3 | 3 / 3 |
| 有充分证据时误拒 | 0 / 5 | 0 / 5 |
| 有充分证据时日期和原文均正确 | 2 / 5 | 5 / 5 |

复用 OpenAI 版的三条规则。当前使用可核对的更正，历史要求更正前已有的对应原文，冲突且无法确认替代关系时拒答。
两个主题还共用确定性答案发布和缓存隔离。公告中的主题标识、官方页面身份和日期提取仍依据各自原文。
GitHub 更正未重述旧日期，因此用链接对应的原公告验证历史日期；仅保留新日期的裁剪段落，
与原公告同时出现时无法确立替代关系。Data Residency 独立问句继续走通用问答。

本轮未测真实语料中的召回率或未登记公告的识别。复跑命令在 `apps/ai-service` 下执行：

```powershell
py -3.12 -X utf8 -m pytest -qs tests/test_rag_freshness.py -k same_window
py -3.12 -X utf8 -m pytest -q
```

两组同窗专项 17 项通过，其中 16 项内容回放和 1 项跨主题及时间视角的缓存回放。
AI 服务全量 1,295 项通过、2 项跳过。
