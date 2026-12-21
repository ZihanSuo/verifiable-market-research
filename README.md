# 新车上市情报简报：多 agent 调研，代码核对

*A multi-agent workflow that researches a newly launched car and writes a one-page management briefing. Code checks every source, quote and number.*

输入一款新车和固定的对比车型，4个研究员并行查价格、技术路线、政策和舆情，最后写成一页英文简报。
研究员交的每条事实都要带网址和原文摘录，代码会拿摘录去网页原文里逐字比对。简报里的每个数字都要能追溯到一条通过核对的事实。

## 先看这个

| 案例 | 简报 | 数字溯源 |
|---|---|---|
| 一汽-大众 ID. AURA L5 对比比亚迪第三代秦PLUS EV、小鹏MONA M03 | [简报](docs/sample_briefing_aura_l5.md)，[事实来源表](docs/sample_briefing_aura_l5_facts.md) | 61/61 |
| 问界新M7 对比上汽大众 ID.ERA 9X | [简报](outputs_v2/aito_m7_vs_id_era_9x/20261221_164508_tiered/briefing.md) | 69/69 |

每次运行的事实表、质检结果和工具调用记录都在 [`outputs_v2/`](outputs_v2/)。

## 怎么做的

| 步骤 | 谁做 | 做什么 |
|---|---|---|
| 1 规划 | 模型 | 把每个维度拆成具体问题，车型范围由 brief 固定 |
| 2 调研 | 4个研究员并行 | 各查一个维度，交结构化事实表 |
| 3 质检 | 代码 | 逐条核对，没过的分支带着问题清单返工，其他分支不重跑 |
| 4 成稿 | 模型，没有搜索工具 | 只用通过质检的事实写简报 |
| 5 终检 | 代码 | 核对每个数字、重算算式、检查有没有漏掉在售版本 |

- 编排用 CrewAI Flow，搜索和抓网页的工具放在自建的 [MCP server](src/briefing_flow/mcp_server.py) 里
- 网页有没有真的打开过，以 server 的记录为准，模型自己说的不算
- 支持断点续跑，token 用量随时落盘

- 搜索服务可以选 Serper 或 Tavily，在 `.env` 里配。brief 的 `market` 决定优先哪个国家和语言的结果

架构和全部质检规则见 [docs/v2_flow.md](docs/v2_flow.md)。

## 结果

同一套流程换不同模型，ID. AURA L5 案例各跑2次：

| | 全部 gpt-4o-mini | 规划和成稿用 gpt-6.3-astra，研究员用 gpt-6.1-terra | 全部 gpt-6.3-astra |
|---|---|---|---|
| 通过核对的事实 | 18 / 26 | 120 / 117 | 295 / 256 |
| 返工后仍作废的事实 | 4 / 5 | 0 / 0 | 0 / 0 |
| 单次花费（美元） | 约0.04 | 0.84 | 没有完整记录 |

最早一版用 gpt-4o-mini 只能通过3条和0条。提升到18条以上，靠的是修工具、返工和框架衔接的问题，没有换模型，也没有放松质检。

每一轮改了什么、前后数字，见 [迭代记录](docs/v2_changelog.md) 和 [完整结果](docs/v2_results.md)。

## 已知限制

- 只有2个案例，每组2次运行
- 代码核对数字和摘录，查不出车型张冠李戴，也查不出除在售版本以外的遗漏
- 媒体和自媒体来源占多数，代码不判断来源质量
- 部分网站拒绝自动访问或没有正文，抓不到就换来源，没有绕过反爬

## 运行

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp -n .env.example .env        # 填入 OPENAI_API_KEY，再选一个搜索服务填 key

PYTHONPATH=. python -m pytest tests/ -q      # 离线测试，不花 API
PYTHONPATH=. python -m src.briefing_flow.main --brief briefs/v2/aura_l5_vs_qin_plus_ev.json --model-profile tiered
```

## 第一代：中国品牌出海研究

这个仓库最早做的是出海市场研究，重点是用代码检查模型写的报告。3个案例、33个归档版本都还在，说明见 [README_v1.md](README_v1.md)，对应标签 `v1-sequential-baseline`。

## 声明

个人学习项目，只用公开信息，和大众、比亚迪、小鹏、问界等公司没有关系。简报由模型生成，读者设定是假想的，不代表任何公司的观点，不应用于实际决策。`outputs/` 里的第一代报告含已知错误，是有意保留的研究材料，见 [DISCLAIMER.md](DISCLAIMER.md)。MIT License。
