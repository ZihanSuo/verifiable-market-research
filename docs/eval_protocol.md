# 评测协议（Eval v2）

冻结日期：2026-09-01。  
尺子：当前仓库里的 `citation_check.py` / `scoring_check.py`，**不回头改冻结包里的报告**。

这页只回答三件事：测什么、怎么复现、哪些数字已经有了。单 Prompt 对照还没跑，空着的格子保持空，不编。

---

## 测试集（就是这三个 brief）

不扩到 30 个案例。三个 brief 已经换过品类和市场，用来测规则是通用还是过拟合。

| id | 案例 | brief | locale | 冻结多模块产出 |
|---|---|---|---|---|
| `flowerknows_th` | 花知晓 → 泰国（彩妆） | `briefs/flowerknows_thailand.json` | `th` | `outputs/花知晓/backup_v4/` |
| `herbeast_uk` | 东边野兽 → 英国（护肤） | `briefs/herbeast_uk_v2.json` | `uk` | `outputs/东边野兽/backup_v8/` |
| `roborock_de` | 石头科技 → 德国（家电） | `briefs/roborock_germany.json` | `de` | `outputs/石头科技/v1/` |

每个案例要打分的文件（缺了就算 e2e 不满）：

- `market_feasibility.md`
- `evidence_gap_fill.md`
- `market_expansion.md`
- `competitor_battlecard.md`

`CHANGELOG.md` / `final_review.md` 不进这五项指标。

---

## 五项机械指标

全部由代码算，零 API。定义锁死，对照实验用同一套。

| 指标 | 怎么算 | 读法 |
|---|---|---|
| **citation_severe** | `citation_check` 的严重问题数（假域名、未填模板、无来源数字、SKU/URL 品类矛盾等） | 越低越好。**全文 0 URL 时这项也会是 0，必须看下一行。** |
| **citation_urls** + **citation_density** | URL 个数；密度 = `10 * severe / urls` | 密度用来抵消报告长短。urls=0 时密度为「—」，并标 **zero_url_trap**。 |
| **scoring_errors** | `scoring_check` 的严重问题数（权重/算术/档位不自洽） | 只在找到评分表时有意义。没有评分表记 0 表、不当满分。 |
| **e2e_file_rate** | 上述 4 个文件里实际存在的比例 | 文件在不等于本轮写过；新跑必须看 mtime / 归档清单。 |
| **wall_clock_sec** / **token_cost_usd** | 一次 kickoff 的墙钟；用量拿得到再填美元 | 冻结包没有这两项，对照跑完再填。记不到成本就留空，只报模型和时长。 |

本周**不算**、也不假装算：

- 观点是否被证据语义支持（要人读或另训裁判模型）
- 人工修改时间
- 现成 `single_agent` 变体——它只跑 `channel_strategy_task`，**不能当研究基线**

引用「能不能打开」用 `experiments/verify_urls.py`，是第 5 天的联网项，不塞进这五项里，避免没网时协议跑不通。

---

## 零成本复现（现在就能跑）

```bash
source .venv/bin/activate
PYTHONPATH=. python -m pytest tests/test_eval_v2.py tests/test_checks.py -q
PYTHONPATH=. python experiments/eval_v2.py freeze
```

`freeze` 会重算三个冻结包，并写入 `experiments/eval_v2_freeze.json`。

### 2026-09-01 当场重算结果

尺子 = 当天 HEAD 的检测代码。

| 案例 | urls | severe | density | scoring_err | e2e_files | zero_url |
|---|---|---|---|---|---|---|
| 花知晓 → 泰国 | 37 | 0 | 0.0 | 1 | 4/4 | no |
| 东边野兽 → 英国 | 36 | 1 | 0.28 | 2 | 3/4 | no |
| 石头科技 → 德国 | 34 | 1 | 0.29 | 0 | 4/4 | no |

读这张表时记住：

1. 东边野兽冻结目录**没有** `evidence_gap_fill.md`，所以 e2e 是 3/4，不是「跑失败」。
2. 东边野兽那 1 处 severe 是后来才编码的「SKU 名与 URL 品类矛盾」，跑 v8 当天曾是 0 严重。两个数字都保留。
3. 花知晓 citation 0 严重，但 scoring 仍有 1 处——引用干净 ≠ 加权总分算对。
4. 石头科技 scoring 0 错，citation 1 严重；结论档位 3.15「暂缓铺货」是这套尺子里唯一算对且会说 no 的金样。

单目录：

```bash
PYTHONPATH=. python experiments/eval_v2.py score outputs/花知晓/backup_v4 --locale th
PYTHONPATH=. python experiments/eval_v2.py score outputs/东边野兽/backup_v8 --locale uk
PYTHONPATH=. python experiments/eval_v2.py score outputs/石头科技/v1 --locale de
```

---

## 对照实验（尚未跑）

目标：同一 brief、同一把尺子，比较 **一条 Prompt 写完全文** vs **现有 `research_only` 四步**。

| 变体 | 含义 | 状态 |
|---|---|---|
| `research_only` | 可行性 → 补证 → 开拓 → 竞品 + 默认 guardrail / tool_audit | 代码已有 |
| `research_single` | **新建**：一个研究 agent、一次任务、一份（或同构四份）研究报告 | **还没接**；禁止拿现有 `--variant single_agent` 顶替 |
| 冻结包 | 历史多模块产出，当作「已加验证的系统」一侧的已有样本 | 上表 |

计划中的跑法（接上变体之后，每个 brief **只跑一次**，禁止为更好看的数字重跑）：

```bash
# 多模块（会覆盖 outputs/*.md，跑完立刻拷走）
PYTHONPATH=. python -m src.marketing_crew.main \
  --variant research_only \
  --brief-file briefs/flowerknows_thailand.json

# 归档到 outputs/ablation_v2/<id>/research_only/
# 然后再跑 research_single，归档到 outputs/ablation_v2/<id>/research_single/
```

归档必须带上 `tool_audit.jsonl`。墙钟从 kickoff 前记到校验打印完。

预算不够就只跑 `flowerknows_th` + `roborock_de`；`herbeast_uk` 的多模块侧用上表冻结包。

---

## 本周不做

- Evidence Store 重构
- 30 个新 brief
- 用 LLM 当「观点-证据支持」裁判
- 改冻结包正文去把 severe 刷成 0
