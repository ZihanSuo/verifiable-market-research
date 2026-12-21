"""scoring_fix：加权总分由代码计算、结论档位由代码统一。

用例来自 2026-09-28 德国案例的真实失败：4 次运行 3 次算错，1 次把结论从「暂缓」翻成「建议进入」。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.marketing_crew.scoring_check import check_scoring_text  # noqa: E402
from src.marketing_crew.scoring_fix import CODE_TAG, fix_scoring_text  # noqa: E402

TABLE = """| 维度 | 权重 | 得分 | 锚点 | 依据 | 来源 |
|---|---|---|---|---|---|
| 需求匹配 | 0.25 | 4 | a | b | c |
| 合规可完成性 | 0.15 | 4 | a | b | c |
| 渠道可达 | 0.20 | 3 | a | b | c |
| 竞争强度 | 0.20 | 2 | a | b | c |
| 品牌资产匹配 | 0.20 | 4 | a | b | c |"""


def _report(head: str, tail: str = "") -> str:
    return f"# 可行性\n\n{head}\n\n## 评分\n\n{TABLE}\n{tail}\n"


def test_wrong_total_flips_band_back_and_adds_note():
    """真实失败：写 3.75（建议进入），实际 3.40（应为暂缓）。"""
    text = _report("- 结论：建议进入（可开始准备）（加权总分 3.75）")
    fixed, rep = fix_scoring_text(text)
    assert rep.total == 3.40 and rep.band == "hold"
    assert "- 结论：先验证假设、暂缓铺货（加权总分 3.40）" in fixed
    assert "> 注：原稿结论写的是「建议进入」" in fixed
    assert f"= 3.40{CODE_TAG}" in fixed


def test_fixed_report_passes_scoring_check():
    text = _report("- 结论：建议进入（加权总分 3.75）", "\n- 加权总分 = 0.25×4 + 0.15×4 + 0.20×3 + 0.20×2 + 0.20×4 = 3.75")
    fixed, _ = fix_scoring_text(text)
    assert check_scoring_text(fixed).errors == []


def test_existing_formula_line_is_rewritten_not_duplicated():
    text = _report("- 结论：先验证假设、暂缓铺货", "\n- 加权总分 = 0.25×4 + 0.15×4 + 0.20×3 + 0.20×2 + 0.20×4 = 3.25")
    fixed, _ = fix_scoring_text(text)
    assert fixed.count("加权总分 = ") == 1
    assert "3.25" not in fixed


def test_correct_report_keeps_band_and_adds_no_note():
    text = _report("- 结论：先验证假设、暂缓铺货（加权总分 3.40）", "\n- 加权总分 = 0.25×4 + 0.15×4 + 0.20×3 + 0.20×2 + 0.20×4 = 3.40")
    fixed, rep = fix_scoring_text(text)
    assert "> 注：" not in fixed
    assert rep.band == "hold"


def test_idempotent():
    text = _report("- 结论：建议进入（加权总分 3.75）")
    once, _ = fix_scoring_text(text)
    twice, _ = fix_scoring_text(once)
    assert once == twice


def test_weights_not_summing_to_one_are_left_alone():
    bad = TABLE.replace("| 0.25 |", "| 0.35 |")
    text = f"- 结论：建议进入\n\n{bad}\n"
    fixed, rep = fix_scoring_text(text)
    assert fixed == text and not rep.applied and "权重和" in rep.skipped_reason


def test_no_table_no_change():
    text = "# 竞品分析\n\n没有评分表。\n"
    fixed, rep = fix_scoring_text(text)
    assert fixed == text and not rep.applied


def test_body_mentions_of_enter_are_not_touched():
    """正文里讨论条件时出现的「建议进入」不属于结论行，不能改。"""
    body = "\n".join(["正文"] * 45) + "\n若能效等级达到 A，则建议进入高端价位带。"
    text = _report("- 结论：建议进入（加权总分 3.75）") + body
    fixed, _ = fix_scoring_text(text)
    assert "若能效等级达到 A，则建议进入高端价位带。" in fixed
