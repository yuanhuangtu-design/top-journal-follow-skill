# 顶刊文献日报系统：交接与维护入口

现状核对日期：2026-12-05。本文说明已实现的能力和维护入口；运行时以配置、代码和Actions实际记录为准。

## 系统用途

持续追踪癫痫、脑电分析、神经兴奋性、视觉/上丘、脑机接口与相关神经科学文献。日报负责可靠采集和入库，候选清单用于扩大视野，周报由明确的贡献判断支持选读。主题相关度、期刊分区和论文价值不混为一项评分。

仓库为 [yuanhuangtu-design/top-journal-follow-skill](https://github.com/yuanhuangtu-design/top-journal-follow-skill)，默认分支 `main`。Skill入口为 [SKILL.md](SKILL.md)。

## 已上线与试运行

| 能力 | 当前状态 | 依据 |
| --- | --- | --- |
| PubMed固定主题日报、翻译、飞书同步 | 已实现 | `scripts/run_daily.py`、`scripts/feishu_sync.py` |
| 分页、进度恢复、失败候选持久化、写后核验 | 已实现 | `scripts/retrieval_policy.py`、`reports/search_progress.json`、`reports/feishu_pending.json` |
| 中文标题、分区定点修复 | 已实现 | Actions中的 `repair_titles`、`repair_rankings` |
| 基础/临床/方法等保守初筛，独立多主题标签 | 已实现 | `scripts/paper_classification.py`、[维度说明](docs/neuroscience-topics-and-orientation.md) |
| 癫痫不限期刊周候选、三本神经科学期刊周候选 | 已实现，仅输出候选 | `--candidate-pool`、`--neuroscience-pool` |
| CNS正刊＋Nature Neuroscience候选视图、飞书研究简报 | 单期人工辅助试运行，2026-12-02核验 | 8篇候选复用主库记录，1份草稿；不是全四刊完整周度扫描 |
| 按科学新意自动选编并定时写入周报/月报 | 未实现 | [编辑标准与试运行边界](docs/weekly-reports.md) |
| Zotero双向联动 | 未实现 | 当前仅有元数据/标识符导入方法，不声称已同步笔记或阅读状态 |

单期试运行的本机脚本、实际文档标识和个人阅读快照不属于可复用自动流水线，未作为成品功能提交。

## 事实来源与模式

- 检索组、期刊、查询、分区门槛、重叠与补抓天数：`config/daily_config.json`。
- 工作流：`.github/workflows/daily_literature_report.yml`。
- 日报：北京时间05:17，07:23、09:41检查完成状态；周日05:30生成候选。GitHub实际触发可能延迟，不能承诺准点。
- 报告及候选：`reports/latest.json`、`reports/weekly_candidates.md`、`reports/weekly_neuroscience.md`。
- 进度、待写、译文缓存：`reports/search_progress.json`、`reports/feishu_pending.json`、`reports/title_translations.json`。

| Actions模式 | 用途 |
| --- | --- |
| `daily` | 正常检索、翻译、同步；通常覆盖截至昨天的3天EDAT |
| `backfill` | 明确组及EDAT起止日期的补抓；先核实是否需要重新检索 |
| `check_connection` | 只读连接、表结构与记录完整读取检查，不验证写入能力 |
| `sync_pending` | 处理已保存候选，不重新检索和翻译 |
| `repair_titles` / `repair_rankings` | 补译文缓存中的空白标题 / 补空白或自动待核验分区 |
| `import_review` | 指定PMID定点补录；按ER或明确选择的A组规则核验 |
| `weekly_candidates` | 生成两类候选清单，不写飞书，不推进日报进度 |

`--no-translate`仅跳过翻译，不能作为“不写飞书”的开关。本地只读检查使用 `python scripts/feishu_sync.py --check`；轻量诊断可用 `python scripts/feishu_diagnose.py`，后者不证明完整读取或业务写入成功。

## 必须保留的业务约束

全表分页查重后按PMID新增，多主题合并为一条文献；自动优先级仅给推荐/浏览，已有“必读”和人工选择保留。读回失败、检索截断或写入不确定不报告完成，候选保留以便续跑。自动分类和标题补全不能覆盖非空人工内容。

中科院2025大类与JCR2026发布版（2025数据）分开存储。ER只以中科院大类一区为新增入口门槛，不能据此清理重要旧文献。私有分区目录、凭据和阅读快照不公开提交。

飞书应用、组织、base和文献table需配套，并明确指定文献表ID。只读、增记录、补空字段、建表和视图管理分别核验。表格角色及发布要求见[飞书说明](docs/feishu-migration.md)。

## 按问题继续阅读

- [日报运行与补跑](docs/daily-report-operations.md)
- [检索策略与漏收定位](docs/search-strategy.md)
- [飞书同步与迁移](docs/feishu-migration.md)
- [期刊分区](docs/journal_rankings.md)与[一区癫痫综述入口](docs/cas1-epilepsy-reviews.md)
- [研究取向与主题](docs/neuroscience-topics-and-orientation.md)
- [周报编辑与试运行](docs/weekly-reports.md)
- [近期使用经验与维护方式](docs/maintenance-lessons.md)

修改前检查当前分支和未提交改动，再读取最新远端默认分支。验证采用现有单元测试、相关命令帮助及必要的检索覆盖案例；不要为检查文档重复运行正式日报或反复全库翻译。
