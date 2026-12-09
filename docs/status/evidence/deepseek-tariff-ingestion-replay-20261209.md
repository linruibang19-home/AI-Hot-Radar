# DeepSeek 中英文价目隔离入库回放

2026-12-09，北京时间。取 DeepSeek 官方[美元价目](https://api-docs.deepseek.com/quick_start/pricing/#model-details)
和[人民币价目](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/#%E6%A8%A1%E5%9E%8B%E7%BB%86%E8%8A%82)。
两个官方入口返回 HTTP 200，均含两款模型、两种时段和三类 token 计价。回放使用独立临时 PostgreSQL 和仓库迁移。
采集日期单独保存，原文没有明确发布日期，内容发布日期留空。正式信源注册表和生产环境均无需参与回放。

| 原始 HTML | SHA-256 |
| --- | --- |
| 美元价目 | 92048d20fbc5dd6be1f045cb3d09c706a8a60262f638cfe5f2688be0053ed157 |
| 人民币价目 | 16bfd0e0bba2faa72b305d156bfc707a7a4676d67f104d57b4930940c75fb689 |

## 正文与去重

通用正文抽取能通过全文门禁，却漏掉两页的合并单元格费率。专项抽取从页面原表读取模型、版本、
分时与计价字段，并保留高峰时刻说明。首次入库新增 2 份原文、2 条内容和 2 条修订，
产生 4 个分块。数据库内保存的 HTML 字节与回放文件 SHA-256 一致。
相同 HTTP 200、HTTP 304 和清空游标重放均新增 0 条内容和 0 条修订，二次分块新增 0 条。
不完整的价格行组在抽取时拒绝。

## 问答与原文

将历史报价和单一币种的官方价目放进同一隔离语料，分别提问「DeepSeek 最新模型有哪些？价格呢？」。
离线固定生成草稿故意使用旧版美元报价。问答服务执行真实 PostgreSQL 检索、原文分块引用和发布校验，
美元及人民币各 12 项费率全部与引用段落一致，两个模型版本均有原文，旧报价漏拦 0。
版本与价目分别引用。费率段落在常规引用预览长度内保留完整列值，链接落到官方模型详情锚点。
用相同的完整 HTML 和隔离语料，调用 DeepSeek 生成与 SiliconFlow 向量及重排服务实测，中文和英文分别核对 12/12 项费率，并保留两款模型版本的原文引用。
旧价未进入最终答案。英文召回向量 3 条，中文召回向量 3 条、关键词 1 条。

## 复跑

- `python scripts/replay_deepseek_tariff_ingestion.py` 使用仓库内精简 HTML 冻结样本，数据库需要 `initdb`、`pg_ctl` 和 pgvector。
- `python scripts/replay_deepseek_tariff_ingestion.py --html-dir <目录>` 使用完整快照，目录中的文件名为 `en.html`、`zh-cn.html`。
- `--env-file <本机配置>` 仅用于补充实测，使用官方 DeepSeek 生成与 SiliconFlow 检索服务，同样复用隔离库。
- `python -m pytest -q` 在 `apps/ai-service` 运行全量 Python 检查。
