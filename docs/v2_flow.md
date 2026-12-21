# v2：新车上市情报简报（Flow + MCP + 代码质检）

分支 `v2-flow`。v1 流水线（`src/marketing_crew`）一行没改，打了标签 `v1-sequential-baseline` 当对照。

## 为什么改

v1 是完全 sequential 的：可行性、补证、开拓、竞品一个接一个跑，竞品任务的上下文里挂着前面三个任务的全部输出。
带来的问题：

- 前面写错的数字和假设，后面直接沿用，错误一路往下传
- 上下文越来越长，后面的 agent 倾向复述前文，不自己查
- 互不依赖的调研也要排队
- 一份报告不合格，只能整条重跑

但 agentic 实验（自主研究版竞品）跑了 4 轮质量都低于模板版，所以也不走“全交给模型自己规划”的路。

## v2 的结构

| 步骤 | 谁做 | 输入 | 输出 |
|---|---|---|---|
| 1 plan | 规划员（强模型） | brief | 每个维度的问题；车型范围由 brief 固定，代码剔除越界车型 |
| 2 research | 4个研究员并行（便宜模型） | 只有自己维度的问题 | 结构化事实表：每行带 URL 和逐字摘录 |
| 3 branch check | 代码 | 事实表 + MCP 审计日志 + 页面缓存 | 没过的分支带问题清单返工，最多2轮，已通过的事实由代码保留；其他分支不重跑 |
| 4 synthesize | 分析师（强模型，无搜索工具） | 只有通过质检的事实 | 英文一页纸简报，每个数字标 [F编号] |
| 5 final check | 代码 | 简报 + 事实 | 数字溯源、算式重算、必需章节；没过重写1次 |

## 工具放在 MCP server

`src/briefing_flow/mcp_server.py` 提供 `search_and_open`、`web_search`、`fetch_page`、`find_in_page` 四个工具。研究员首选 `search_and_open`：搜索后由 server 打开网页，返回含关键词的原文行。

- 换 agent 框架不用重写工具，CrewAI、Claude Code 都能接
- 审计记录在 server 这一侧写，模型说“打开过”不算数，server 日志里有成功记录才算
- 抓到的页面全文存缓存，质检时拿摘录去原文里逐字比对

## 质检规则

事实表（`checks.check_table`）：

| 代码 | 严重度 | 判据 |
|---|---|---|
| missing_url / fake_domain | 严重 | 没有链接，或占位域名 |
| not_fetched | 严重 | 这个分支没有用 fetch_page 成功打开过这个 URL |
| quote_not_found | 严重 | 摘录在页面原文里找不到（忽略空白、常见全角标点、最外层引号和末尾一个标点） |
| value_not_in_quote | 严重 | 值里的数字不在摘录里 |
| entity_out_of_scope | 严重 | 车型不在本维度范围 |
| uncovered_entity | 严重 | 某个车型既没有事实，也没在 gaps 里说明 |
| empty_value | 严重 | 值是空的，或者写的是“N/A”“不明”“暂无相关信息” |
| title_as_evidence | 严重 | 摘录只是网页标题，而且标题里没有“值”的意思 |
| missing_lineup | 严重 | 维度要求在售版本清单，某个车型没交，也没在 gaps 里说明 |
| missing_metric | 严重 | 对比表要用的指标没交，也没在 gaps 里说明 |
| bad_metric / unknown_version / bad_label | 严重 | 指标读不出唯一一个数字，版本名和在售清单对不上，英文短名里多了数字 |
| homepage_as_evidence | 提醒 | 首页当证据 |
| weak_support | 提醒 | 摘录可能撑不起“值”：有摘录里没有的英文术语，或字面几乎不重合。会误报，不作废事实 |

简报（`checks.check_briefing`）：带数字的句子必须引用事实；数字要在被引用事实里找到（“10.99万”和“109,900”视为同一个数）；显式算式 `a - b = c` 会被重算；型号里的数字（L5、M03、5S）不算；事实里的“n万”写成 n thousand 会报 `wrong_unit`；在售版本清单里的版本没提到会报 `lineup_omitted`；一条通过的事实都没有时报 `no_verified_facts`。终稿引用了 `weak_support` 的事实时不算不合格，编号记在 `run_summary.json` 的 `weak_refs` 里，交付前要人看。

## 模型

`src/briefing_flow/config/models.yaml` 按角色配置：

- `baseline`：全部 gpt-4o-mini，用来单独测架构的作用
- `tiered`：规划和成稿用 gpt-6.3-astra，研究员用 gpt-6.1-terra
- `strong`：全部用 gpt-6.3-astra

## 运行

```bash
# 只读配置，不调 API
PYTHONPATH=. python -m src.briefing_flow.main --brief briefs/v2/aura_l5_vs_qin_plus_ev.json --dry-run

# 真跑（花 OpenAI 和 Serper 额度）
PYTHONPATH=. python -m src.briefing_flow.main --brief briefs/v2/aura_l5_vs_qin_plus_ev.json --model-profile baseline
PYTHONPATH=. python -m src.briefing_flow.main --brief briefs/v2/aura_l5_vs_qin_plus_ev.json --model-profile tiered

# 中途断了，从断点接着跑。加 --dry-run 只看会接着做什么
PYTHONPATH=. python -m src.briefing_flow.main --brief briefs/v2/aura_l5_vs_qin_plus_ev.json --resume outputs_v2/<case>/<run>

# 离线测试
PYTHONPATH=. python -m pytest tests/ -q
```

每次运行的产物在 `outputs_v2/<case>/<时间>_<profile>/`：规划、每个分支每一轮的事实表和质检结果、MCP 审计日志、简报各版本、`run_summary.json`（耗时、返工次数、通过和作废的事实数、数字溯源率、各角色 token 用量）。

## 核心对比和建议

全程不需要人参与。`compare.py` 用打了 `metric` 标记的事实生成四张表，直接插进简报，模型改不了表里的数字：

- 核心对比：指导价、限时价、CLTC纯电续航、领航辅助起配版本
- 到手价：开票价 + 购置税 - 全国置换补贴。税率、减免和补贴都来自查到的政策，缺一项就整张表不算。结果记成 `kind=computed` 的事实，可以被引用
- 全部在售版本
- 月销量，最多最近8个月

同一项有互相冲突的数字时不挑一个用，在表后标出来，也记进 `run_summary.json` 的 `conflicts`。

结尾的 Recommendations 不限条数。每条要有引用，并写明什么情况下不成立（`rec_no_evidence`、`rec_no_condition`）。证据撑不起任何建议时，写明证据不足也算合格。建议好不好，代码判断不了。

跑完自动导出 `briefing.docx`。旧的运行目录也可以单独导出：`python -m src.briefing_flow.export <run目录> --title "..."`。

## 搜索服务和市场

`.env` 里的 `SEARCH_PROVIDER` 选 `serper`（默认）或 `tavily`，填对应的 key。启动时先检查配置。额度中途用完会立即停下，充值或换服务后用 `--resume` 接着跑。

brief 里可以写 `market`，不写就是中国、中文：

```json
"market": {"country": "th", "language": "th", "only_language": true}
```

国家和语言只影响排序。`only_language` 只留这种语言的网页，只有 Tavily 支持。

## 换行业

行业内容全部写在 brief 里，不用改代码。提示词模板里的核对规则（逐字摘录、数字要有出处、查不到写进缺口、建议要有依据）是固定的，brief 改不了，因为代码按这些规则核对。

| 字段 | 填什么 |
|---|---|
| `industry`、`analyst_role`、`audience`、`task_en` | 研究员和分析师的身份，报告给谁看，写什么 |
| `wording` | 研究对象叫什么，用哪种价格，版本名包含哪几项，去哪类页面核对 |
| `money` | 货币单位。`wan` 按万元读，`plain` 按原数字读 |
| `metrics` | 要对比的指标。每项写怎么查（`how`）、怎么读（`unit`）、怎么摆（`display`） |
| `sections` | 中间几节的标题。Key Takeaways、Data Gaps、Recommendations 固定有 |
| `calculator` | 可选的专用计算。目前只有中国新能源车到手价 |

同一行业的配置可以放进一个文件，用 `"extends": "profiles/cn_auto.json"` 引用，brief 自己写了的字段优先。
字段写错在启动时就会报出来，不会花到模型的钱。可以先加 `--dry-run` 看。

现成的例子：汽车 `briefs/v2/aura_l5_vs_qin_plus_ev.json`，泰国彩妆 `briefs/v2/flowerknows_thailand.json`。**彩妆这份只做过离线测试，还没有真跑过。**

## 断点续跑

- 规划、每个分支每一轮的事实表、每版初稿都已落盘。续跑时已合格的分支不再调研，没合格的用剩下的返工次数，成稿从已有的初稿接着改。
- 旧事实表用当前规则重新质检，不采信旧的质检结果。事实有变化时 [F编号] 会错位，旧初稿改名为 `stale_briefing_try*.md` 留着，重新成稿。
- 模型沿用目录名里的配置，不能换模型续跑。需要 `pages/` 网页缓存，它不进仓库，所以只能在原来那台机器上续。
- 余额不足或密钥无效时立即停下，不消耗返工次数，也不会拿残缺的事实去成稿。
- `progress.json` 在每次模型调用后更新耗时和用量。`run_summary.json` 新增 `sessions`（跑了几次）和 `usage_complete`（为 false 表示中断前的用量没有记录）。

## 对比实验

结果见 `docs/v2_results.md`，迭代过程见 `docs/v2_changelog.md`。

## 已知限制

- 部分站点反爬较严或没有正文，`fetch_page` 只做普通 HTTP 请求，拿不到 JS 渲染的内容。抓不到会如实报错并计入审计，不会假装成功
- 摘录比对是字面比对，页面改版后旧摘录会失效
- 舆情维度目前只能抓公开网页，拿不到 App 内评论
