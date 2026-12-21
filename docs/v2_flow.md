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
| 3 branch check | 代码 | 事实表 + MCP 审计日志 + 页面缓存 | 没过的分支带问题清单返工，最多2轮；其他分支不重跑 |
| 4 synthesize | 分析师（强模型，无搜索工具） | 只有通过质检的事实 | 英文一页纸简报，每个数字标 [F编号] |
| 5 final check | 代码 | 简报 + 事实 | 数字溯源、算式重算、必需章节；没过重写1次 |

## 工具放在 MCP server

`src/briefing_flow/mcp_server.py` 提供 `web_search`、`fetch_page`、`find_in_page` 三个工具。

- 换 agent 框架不用重写工具，CrewAI、Claude Code 都能接
- 审计记录在 server 这一侧写，模型说“打开过”不算数，server 日志里有成功记录才算
- 抓到的页面全文存缓存，质检时拿摘录去原文里逐字比对

## 质检规则

事实表（`checks.check_table`）：

| 代码 | 严重度 | 判据 |
|---|---|---|
| missing_url / fake_domain | 严重 | 没有链接，或占位域名 |
| not_fetched | 严重 | 这个分支没有用 fetch_page 成功打开过这个 URL |
| quote_not_found | 严重 | 摘录在页面原文里找不到（忽略空白和常见全角标点） |
| value_not_in_quote | 严重 | 值里的数字不在摘录里 |
| entity_out_of_scope | 严重 | 车型不在本维度范围 |
| uncovered_entity | 严重 | 某个车型既没有事实，也没在 gaps 里说明 |
| homepage_as_evidence | 提醒 | 首页当证据 |

简报（`checks.check_briefing`）：带数字的句子必须引用事实；数字要在被引用事实里找到（“10.99万”和“109,900”视为同一个数）；显式算式 `a - b = c` 会被重算；型号里的数字（L5、M03、5S）不算。

## 模型

`src/briefing_flow/config/models.yaml` 按角色配置：

- `baseline`：全部 gpt-4o-mini，用来单独测架构的作用
- `tiered`：规划和成稿用 gpt-6.3-astra，研究员用便宜一档

## 运行

```bash
# 只读配置，不调 API
PYTHONPATH=. python -m src.briefing_flow.main --brief briefs/v2/aura_l5_vs_qin_plus_ev.json --dry-run

# 真跑（花 OpenAI 和 Serper 额度）
PYTHONPATH=. python -m src.briefing_flow.main --brief briefs/v2/aura_l5_vs_qin_plus_ev.json --model-profile baseline
PYTHONPATH=. python -m src.briefing_flow.main --brief briefs/v2/aura_l5_vs_qin_plus_ev.json --model-profile tiered

# 离线测试
PYTHONPATH=. python -m pytest tests/ -q
```

每次运行的产物在 `outputs_v2/<case>/<时间>_<profile>/`：规划、每个分支每一轮的事实表和质检结果、MCP 审计日志、简报各版本、`run_summary.json`（耗时、返工次数、通过和作废的事实数、数字溯源率、各角色 token 用量）。

## 对比实验（待跑）

| 组 | 架构 | 模型 | 回答的问题 |
|---|---|---|---|
| A | v1 sequential | gpt-4o-mini | 基线 |
| B | v2 flow | gpt-4o-mini | 只换架构有没有用 |
| C | v2 flow | tiered | 再换模型有没有用 |

注意：v1 的产出是出海研究报告，v2 是新车简报，任务不同。A 和 B 要可比，需要让 v1 也跑一个汽车 brief，或者只比两边都有的指标（引用通过率、严重问题数、成本、耗时）。

## 已知限制

- 汽车之家、懂车帝等站点反爬较严，`fetch_page` 只做普通 HTTP 请求，拿不到 JS 渲染的内容。抓不到会如实报错并计入审计，不会假装成功
- 摘录比对是字面比对，页面改版后旧摘录会失效
- 舆情维度目前只能抓公开网页，拿不到 App 内评论
