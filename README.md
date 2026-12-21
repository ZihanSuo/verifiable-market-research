# 可核查的市场调研 agent

*Verifiable market research: agents research in parallel, code checks every source, quote and number, then a short market briefing comes out.*

写一份 brief，说明研究谁、和谁比、比哪些指标。4到5个研究员 agent 并行调研，代码逐条核对来源和数字，最后自动生成一份英文市场简报和 Word。全程不需要人参与。

## 先看这个

| 案例 | 简报 | 数字溯源 |
|---|---|---|
| 一汽-大众 ID. AURA L5 对比比亚迪第三代秦PLUS EV、小鹏MONA M03 | [简报](outputs_v2/aura_l5_vs_qin_plus_ev/20261221_175235_tiered/briefing.md)，[Word](outputs_v2/aura_l5_vs_qin_plus_ev/20261221_175235_tiered/briefing.docx) | 36/36 |
| 问界新M7 对比上汽大众 ID.ERA 9X | [简报](outputs_v2/aito_m7_vs_id_era_9x/20261221_164508_tiered/briefing.md) | 69/69 |

ID. AURA L5 那次运行时是35/36，差的是版本名里的数字被误判，修正规则后重算为36/36，过程见迭代记录。

## 怎么保证能核查

| 做法 | 说明 |
|---|---|
| 摘录逐字比对 | 每条事实都带网址和原文摘录，代码拿摘录去网页原文里找，找不到就作废 |
| 打开过才能引用 | 网页有没有真的打开，以 [MCP server](src/briefing_flow/mcp_server.py) 的记录为准，模型自己说的不算 |
| 数字追溯到来源 | 简报里每个带数字的句子都要引用事实，数字对不上就重写 |
| 对比表由代码生成 | 价格范围、到手价、月销量由代码取数和计算，模型改不了 |
| 建议要有依据 | 不限条数，每条要引用事实，并写明什么情况下不成立 |
| 查不到就说 | 写进 Data Gaps。来源互相冲突时标出来，不挑一个用 |

## 流程

| 步骤 | 谁做 | 做什么 |
|---|---|---|
| 1 规划 | 模型 | 把每个维度拆成具体问题，对比范围由 brief 固定 |
| 2 调研 | 研究员并行 | 各查一个维度，交结构化事实表 |
| 3 质检 | 代码 | 逐条核对，没过的分支带着问题清单返工，其他分支不重跑 |
| 4 成稿 | 模型，没有搜索工具 | 只用通过质检的事实写简报 |
| 5 终检 | 代码 | 核对数字、算式、建议的依据，检查有没有漏掉在售版本 |

编排用 CrewAI Flow，支持断点续跑。架构和全部质检规则见 [docs/v2_flow.md](docs/v2_flow.md)。

## 换行业、换市场

行业内容都写在 brief 里：研究员的身份、报告给谁看、对比哪些指标、用什么货币、报告分哪几节。搜索可以指定国家和语言。核对规则是固定的，brief 改不了。

目前只在中国汽车市场验证过。[泰国彩妆的 brief](briefs/v2/flowerknows_thailand.json) 已经写好，只做过离线测试，还没有真跑。

## 结果

ID. AURA L5 案例，同一套流程换不同模型，各跑2次：

| | 全部 gpt-4o-mini | 规划和成稿用 gpt-6.3-astra，研究员用 gpt-6.1-terra | 全部 gpt-6.3-astra |
|---|---|---|---|
| 通过核对的事实 | 18 / 26 | 120 / 117 | 295 / 256 |
| 返工后仍作废的事实 | 4 / 5 | 0 / 0 | 0 / 0 |
| 单次花费（美元） | 约0.04 | 0.84 | 没有完整记录 |

最早一版用 gpt-4o-mini 只能通过3条和0条。提升到18条以上，靠的是修工具、返工和框架衔接的问题，没有换模型，也没有放松质检。

加上销量维度和代码生成的对比表以后，中间那档配置跑一次1.11美元、约7分钟。

每一轮改了什么、哪里坏过、前后数字，见 [迭代记录](docs/v2_changelog.md) 和 [完整结果](docs/v2_results.md)。

## 已知限制

- 只有2个案例，都是中国汽车市场
- 代码核对数字和摘录，查不出张冠李戴，也查不出除在售版本以外的遗漏
- 媒体和自媒体来源占多数，代码不判断来源质量
- 建议有没有依据能查，建议好不好查不了
- 部分网站拒绝自动访问或没有正文，抓不到就换来源，没有绕过反爬

## 运行

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp -n .env.example .env        # 填 OPENAI_API_KEY，再从 Serper、Tavily 里选一个填 key

PYTHONPATH=. python -m pytest tests/ -q      # 离线测试，不花 API
PYTHONPATH=. python -m src.briefing_flow.main --brief briefs/v2/aura_l5_vs_qin_plus_ev.json --model-profile tiered --dry-run   # 只检查配置
PYTHONPATH=. python -m src.briefing_flow.main --brief briefs/v2/aura_l5_vs_qin_plus_ev.json --model-profile tiered
```

## 第一代：中国品牌出海研究

最早做的是出海市场研究，覆盖彩妆（泰国）、护肤（英国）和家电（德国），重点是用代码检查模型写的报告。3个案例、33个归档版本都还在，说明见 [README_v1.md](README_v1.md)，对应标签 `v1-sequential-baseline`。

## 声明

个人学习项目，只用公开信息，和文中提到的公司没有关系。简报由模型生成，读者设定是假想的，不代表任何公司的观点，不应用于实际决策。`outputs/` 里的第一代报告含已知错误，是有意保留的研究材料，见 [DISCLAIMER.md](DISCLAIMER.md)。MIT License。
