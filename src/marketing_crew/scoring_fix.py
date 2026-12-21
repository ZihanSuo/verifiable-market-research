"""加权总分由代码计算，并据此统一结论档位。

## 为什么

2026-09-28 德国案例 4 次运行里 3 次把加权总分算错，其中 1 次把结论从「暂缓」翻成
「建议进入」（写 3.75，实际 3.40）。原来的 scoring guardrail 是「发现算错就退回让模型重算」，
本质上还是让模型心算。加权求和是确定性运算，档位阈值是明确规则（规则 8.6：总分决定
结论档位，不留解释空间），所以这一步应该由代码直接完成，不需要模型参与。

## 做什么

1. 从评分表读出各维「权重 | 得分」，权重和须为 1，否则不改、只报告
2. 代码计算总分，重写「加权总分 = …」算式行（没有就插在评分表后面），标注「由代码计算」
3. 含「总分」的散文行、表格总分行里的数字换成代码结果
4. 开头结论行（前 40 行）档位与总分不符时改成正确档位，并在下一行加注说明原稿写法

模型打的各维得分不动：打分是判断，交给模型和人；算术和档位是规则，交给代码。

## 用法

- 流水线内：task yaml 写 `guardrail: scoring_fix`（可与其他 guardrail 逗号组合）
- 事后修单个文件：`python -m src.marketing_crew.scoring_fix outputs/market_feasibility.md [--inplace]`
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .scoring_check import (
    _BAND_LABEL,
    _CONCLUSION_PATTERNS,
    _PAIR_RE,
    _TABLE_WEIGHT_SCORE_RE,
    _TOTAL_LINE_RE,
    _band_of,
    _plausible_total,
)

CODE_TAG = "（由代码计算）"

# 各档位在正文里可能出现的写法，替换时先匹配更长的
_BAND_PHRASES = {
    "enter": ("建议进入（可开始准备）", "建议进入(可开始准备)", "建议进入", "建议进"),
    "hold": ("先验证假设、暂缓铺货", "暂缓铺货", "先验证假设", "暂缓", "先验证"),
    "no": ("暂不建议进入", "不建议进入", "暂不建议", "不建议"),
}
_NEAR_TOTAL_RE = re.compile(r"((?:加权)?总分[^0-9\n]{0,12}?)(\d+\.?\d*)")


@dataclass
class FixReport:
    applied: bool = False
    total: float | None = None
    band: str = ""
    changes: list[str] = field(default_factory=list)
    skipped_reason: str = ""


def _line_band(line: str) -> tuple[str, str] | None:
    for band, words in _CONCLUSION_PATTERNS:
        for w in words:
            if w in line:
                return band, w
    return None


def _swap_band_phrase(line: str, old_band: str, new_label: str) -> str:
    for phrase in _BAND_PHRASES[old_band]:
        if phrase in line:
            return line.replace(phrase, new_label, 1)
    return line


def _is_formula_line(line: str) -> bool:
    m = _TOTAL_LINE_RE.search(line)
    return bool(m and _PAIR_RE.search(m.group(1)))


def _replace_total_numbers(line: str, total_str: str) -> str:
    if "|" in line:
        # 表格总分行：总分在最后一列，替换最后一个落在 [1,5] 的数字
        nums = list(re.finditer(r"\d+\.?\d*", line))
        for m in reversed(nums):
            try:
                if _plausible_total(float(m.group())):
                    return line[: m.start()] + total_str + line[m.end() :]
            except ValueError:
                continue
        return line

    def _sub(m: re.Match) -> str:
        try:
            ok = _plausible_total(float(m.group(2)))
        except ValueError:
            ok = False
        return m.group(1) + total_str if ok else m.group(0)

    return _NEAR_TOTAL_RE.sub(_sub, line)


def fix_scoring_text(text: str) -> tuple[str, FixReport]:
    report = FixReport()
    lines = text.splitlines()
    rows = [(i, _TABLE_WEIGHT_SCORE_RE.search(l)) for i, l in enumerate(lines)]
    rows = [(i, m) for i, m in rows if m]
    if len(rows) < 3:
        report.skipped_reason = "未找到评分表（少于 3 行「权重 | 得分」）"
        return text, report

    pairs = [(float(m.group(1)), int(m.group(2))) for _, m in rows]
    weight_sum = sum(w for w, _ in pairs)
    if abs(weight_sum - 1.0) > 0.011:
        report.skipped_reason = f"权重和为 {weight_sum:.2f}，不等于 1，无法可靠计算，未改动"
        return text, report

    total = round(sum(w * s for w, s in pairs), 2)
    band = _band_of(total)
    label = _BAND_LABEL[band]
    total_str = f"{total:.2f}"
    report.total, report.band, report.applied = total, band, True

    terms = " + ".join(f"{w:.2f}×{s}" for w, s in pairs)
    formula = f"- 加权总分 = Σ(权重×得分) = {terms} = {total_str}{CODE_TAG}"

    out: list[str] = []
    has_formula = any(_is_formula_line(l) for l in lines)
    formula_done = False
    note_added = False
    last_table_row = rows[-1][0]

    for idx, line in enumerate(lines):
        if _is_formula_line(line):
            if formula_done:
                report.changes.append(f"删除重复算式行：{line.strip()[:80]}")
                continue
            if line.strip() != formula:
                report.changes.append(f"算式行改写：{line.strip()[:80]}")
            out.append(formula)
            formula_done = True
            continue

        new = line
        original_band = _line_band(line)
        is_head_conclusion = idx < 40 and ("结论" in line or "建议" in line) and "|" not in line
        touches_total = "总分" in line and CODE_TAG not in line

        if touches_total:
            new = _replace_total_numbers(new, total_str)
        if (touches_total or is_head_conclusion) and original_band and original_band[0] != band:
            new = _swap_band_phrase(new, original_band[0], label)

        if new != line:
            band_changed = original_band and original_band[0] != band and label in new
            kind = "结论档位改为「" + label + "」" if band_changed else "总分数字更新"
            report.changes.append(f"{kind}：{line.strip()[:80]}")
        out.append(new)

        if is_head_conclusion and original_band and original_band[0] != band and not note_added and new != line:
            out.append(
                f"> 注：原稿结论写的是「{_BAND_LABEL[original_band[0]]}」，与加权总分 {total_str} "
                f"不符。按规则（≥3.5 建议进入 / 2.5–3.5 先验证假设、暂缓铺货 / <2.5 暂不建议），"
                f"由代码改为「{label}」。正文论证未随之修改，请人工复核。"
            )
            note_added = True

        # 原稿完全没有算式行：插在评分表结束之后
        if not has_formula and not formula_done and idx >= last_table_row:
            nxt = lines[idx + 1] if idx + 1 < len(lines) else ""
            if not nxt.lstrip().startswith("|"):
                out += ["", formula]
                formula_done = True
                report.changes.append("原稿缺少算式行，已在评分表后插入")

    fixed = "\n".join(out)
    if text.endswith("\n"):
        fixed += "\n"
    return fixed, report


def render_fix_report(report: FixReport, label: str = "") -> str:
    head = f"[scoring_fix] {label}".rstrip()
    if not report.applied:
        return f"{head}：跳过，{report.skipped_reason}"
    lines = [f"{head}：加权总分 {report.total:.2f}，档位「{_BAND_LABEL[report.band]}」"]
    lines += [f"  - {c}" for c in report.changes] or ["  - 原稿已正确，无改动"]
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    if not argv:
        print("用法：python -m src.marketing_crew.scoring_fix <报告.md> [--inplace]")
        return 2
    path = Path(argv[0])
    fixed, report = fix_scoring_text(path.read_text(encoding="utf-8"))
    print(render_fix_report(report, str(path)))
    if "--inplace" in argv and report.applied:
        path.write_text(fixed, encoding="utf-8")
    elif "--inplace" not in argv:
        sys.stdout.write("\n" + fixed)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
