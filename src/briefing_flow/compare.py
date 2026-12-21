"""代码生成的对比表。模型只解读，不碰计算。

对比哪些指标、怎么读、怎么摆，都来自 brief.metrics，这里不认识任何行业。
研究员给关键事实打上 metric 标记，代码据此取数。标记错了、数字读不出来、版本名对不上清单，
都会在分支质检时返工（checks.check_table）。同一项有互相冲突的数字时不挑一个用，直接标出来。
某个行业专用的计算（比如中国买新能源车的到手价）放在 calculators.py，brief 里点名才会用。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .models import BriefingBrief, Fact, MetricSpec

NOT_VERIFIED = "Not verified"
MONTH_RE = re.compile(r"^20\d\d-(0[1-9]|1[0-2])$")
_NUM = r"\d+(?:,\d{3})*(?:\.\d+)?"
_CN = {c: i for i, c in enumerate("零一二三四五六七八九")}


def metric_instructions(brief: BriefingBrief, names: list[str]) -> str:
    specs = [brief.metric(n) for n in names]
    lines = ["本维度的下面几项要给代码做对比表用。对应的事实除了照常写，还要填 \"metric\"，其他事实的 metric 留空："]
    lines += [f"- {m.name}（{m.label}）：{m.how}{HOW_NOTES.get(m.display, '')}。" for m in specs]
    lines.append(f"每个{brief.wording.object}的每一项都要有，政策类的项全表有一条就行。查不到就在 gaps 里写“{brief.wording.object}名：未找到” 加上括号里的名称，政策类写“未找到” 加名称。"
                 "带 metric 的 value 只能有一个数字，不要写区间。")
    if any(m.unit == "text" and m.display == "list" for m in specs):
        lines.append("文字类的指标一条只写一项，并在 label_en 里写英文短名。")
    return "\n".join(lines)


# 用法固定的写法由代码补上，brief 的 how 里不用再写
HOW_NOTES = {"monthly": "。每个月一条，尽量查连续6个月，口径要一致。attribute 只写月份，格式 2026-01；value 只写数量"}


# ---------------------------------------------------------------- 读数


def _cn_number(text: str) -> float | None:
    """百分之后面的中文数字，只支持100以内的整数。"""
    if text == "十":
        return 10.0
    m = re.fullmatch(r"([一二三四五六七八九])?(十)?([一二三四五六七八九])?", text)
    if not text or not m:
        return None
    tens, ten, ones = m.groups()
    if ten:
        return (_CN[tens] if tens else 1) * 10.0 + (_CN[ones] if ones else 0)
    return float(_CN[text]) if len(text) == 1 else None


def read_number(fact: Fact, brief: BriefingBrief) -> float | None:
    """按指标的单位读出数字，没有标记的当金额读（版本清单）。读不出唯一一个数字就返回 None，不猜。"""
    spec = brief.metric(fact.metric)
    unit = spec.unit if spec else "money"
    v = fact.value.replace("，", ",").replace("％", "%")
    nums = [float(n.replace(",", "")) for n in re.findall(_NUM, v)]
    if unit == "pct":
        if not nums and "减半" in v:
            return 50.0
        if not nums and (m := re.search(r"百分之([零一二三四五六七八九十]+)", v)):
            return _cn_number(m.group(1))
        return nums[0] if len(nums) == 1 and "%" in v else None
    if len(nums) != 1:
        return None
    if unit != "money":
        return nums[0]
    if brief.money.unit == "wan":
        return nums[0] if "万" in v else nums[0] / 10000 if "元" in v and nums[0] >= 1000 else None
    return nums[0] * 10000 if "万" in v else nums[0]


def version_key(name: str) -> str:
    return re.sub(r"\s", "", name).lower()


class View:
    """按对象和指标取事实。编号就是简报里的 F 编号。"""

    def __init__(self, brief: BriefingBrief, facts: list[Fact]):
        self.brief, self.facts = brief, facts
        self.conflicts: list[str] = []

    def read(self, items: list[tuple[int, Fact]]) -> list[tuple[int, Fact, float]]:
        rows = [(i, f, read_number(f, self.brief)) for i, f in items]
        return [r for r in rows if r[2] is not None]

    def pick(self, entity: str | None, metric: str) -> list[tuple[int, Fact]]:
        return [(i, f) for i, f in enumerate(self.facts, 1) if f.metric == metric and entity in (None, f.entity)]

    def lineup(self, entity: str) -> list[tuple[int, Fact, float]]:
        return sorted(self.read([(i, f) for i, f in enumerate(self.facts, 1) if f.kind == "lineup" and f.entity == entity]),
                      key=lambda r: r[2])

    def single(self, items: list[tuple[int, Fact]], what: str) -> tuple[int, Fact, float] | None:
        """同一项有不同数字就不用，记进冲突。"""
        read = self.read(items)
        if len({r[2] for r in read}) > 1:
            self.conflicts.append(f"{what}: " + ", ".join(f"{r[2]:g} [F{r[0]}]" for r in read))
            return None
        return read[0] if read else None

    def name(self, entity: str) -> str:
        return self.brief.names_en.get(entity, entity)

    def for_version(self, entity: str, metric: str, version: str) -> list[tuple[int, Fact]]:
        return [(i, f) for i, f in self.pick(entity, metric) if version_key(f.attribute) == version_key(version)]

    def version_value(self, entity: str, metric: str, version: str) -> tuple[int, Fact, float] | None:
        spec = self.brief.metric(metric)
        return self.single(self.for_version(entity, metric, version), f"{self.name(entity)} {version} {(spec.label_en or spec.name).lower()}")


def label(f: Fact) -> str:
    return f.label_en or f.attribute


def full_name(car: str, version: str) -> str:
    """车名和版本名拼在一起，车名结尾和版本开头重复的词只留一个（Qin PLUS EV + EV 505KM）。"""
    words = version.split()
    if len(words) > 1 and car.split()[-1].lower() == words[0].lower():
        words = words[1:]
    return " ".join([car, *words])


@dataclass
class Comparison:
    price_tables: str = ""
    sales_table: str = ""
    conflicts: list[str] | None = None

    @property
    def text(self) -> str:
        return "\n\n".join(t for t in (self.price_tables, self.sales_table) if t)


def computed_facts(brief: BriefingBrief, facts: list[Fact]) -> list[Fact]:
    """brief 点名了专用计算才有。结果作为 kind=computed 的事实接在后面，简报能像普通事实一样引用。"""
    from .calculators import CALCULATORS

    return CALCULATORS[brief.calculator].facts(View(brief, facts)) if brief.calculator else []


# ---------------------------------------------------------------- 表格


def md_table(rows: list[list[str]]) -> str:
    rows = [[c.replace("|", "/") for c in r] for r in rows]
    return "\n".join("| " + " | ".join(r) + " |" for r in [rows[0], ["---"] * len(rows[0]), *rows[1:]])


def span(items: list[tuple[int, Fact, float]], unit: str = "", digits: int = 2) -> str:
    """最小到最大，并引用两端的事实。"""
    if not items:
        return NOT_VERIFIED
    lo, hi = min(items, key=lambda r: r[2]), max(items, key=lambda r: r[2])
    fmt = lambda x: f"{x:.{digits}f}"
    if lo[2] == hi[2]:
        return f"{fmt(lo[2])}{unit} [F{lo[0]}]"
    return f"{fmt(lo[2])} to {fmt(hi[2])}{unit} [F{lo[0]}][F{hi[0]}]"


def _cell(view: View, entity: str, m: MetricSpec) -> str:
    """核心对比表里的一格。"""
    items = view.pick(entity, m.name)
    if m.display == "range":
        got = view.read(items)
        note = ", trade-in required" if got and all(f.needs_trade_in for _, f, _ in got) else ""
        money = m.unit == "money"
        return span(got, "%" if m.unit == "pct" else m.suffix, view.brief.money.decimals if money else m.decimals) + note
    if m.display == "cheapest_version":
        have = {version_key(f.attribute): i for i, f in items}
        hit = next(((i, f, p) for i, f, p in view.lineup(entity) if version_key(f.attribute) in have), None)
        if not hit:
            return NOT_VERIFIED
        return f"{label(hit[1])}, {hit[2]:.{view.brief.money.decimals}f} [F{hit[0]}][F{have[version_key(hit[1].attribute)]}]"
    cells: dict[str, int] = {}
    for i, f in items:
        cells.setdefault((f.label_en or f.value).strip(), i)
    return "; ".join(f"{text} [F{i}]" for text, i in cells.items()) or NOT_VERIFIED


def _monthly(view: View, m: MetricSpec) -> str:
    rows_in = [(i, f) for i, f in view.pick(None, m.name) if MONTH_RE.match(f.attribute.strip())]
    if not rows_in:
        return ""
    months = sorted({f.attribute.strip() for _, f in rows_in})[-8:]
    rows, missing = [[m.label_en or m.name, *months]], []
    for e in view.brief.entities:
        cells = []
        for month in months:
            got = view.single([(i, f) for i, f in rows_in if f.entity == e and f.attribute.strip() == month],
                              f"{view.name(e)} {(m.label_en or m.name).lower()} {month}")
            cells.append(f"{got[2]:,.{m.decimals}f} [F{got[0]}]" if got else "n/a")
        if set(cells) == {"n/a"}:
            missing.append(view.name(e))
        else:
            rows.append([view.name(e), *cells])
    return md_table(rows) + (f"\n\nNo verified monthly data for {', '.join(missing)}." if missing else "")


def build_comparison(brief: BriefingBrief, facts: list[Fact]) -> Comparison:
    view, ents, w = View(brief, facts), brief.entities, brief.wording
    if not any(f.metric or f.kind == "lineup" for f in facts):
        return Comparison(conflicts=[])
    has_lineup = any(d.need_lineup for d in brief.dimensions) or any(f.kind == "lineup" for f in facts)

    rows = [["", *[view.name(e) for e in ents]]]
    if has_lineup:
        rows.append([w.price_en, *[span(view.lineup(e), digits=brief.money.decimals) for e in ents]])
    rows += [[m.label_en or m.name, *[_cell(view, e, m) for e in ents]] for m in brief.metrics if m.per_entity and m.display not in ("monthly", "hidden")]
    parts = [f"**Core comparison** (prices in {brief.money.label})\n\n" + md_table(rows)] if len(rows) > 1 else []

    if brief.calculator:
        from .calculators import CALCULATORS
        parts += filter(None, [CALCULATORS[brief.calculator].table(view)])
    if has_lineup:
        parts.append(f"**All versions on sale** ({w.price_en.lower()}, {brief.money.label})\n\n" + md_table([
            [w.object_en.capitalize(), "Versions"],
            *[[view.name(e), "; ".join(f"{label(f)} {p:.{brief.money.decimals}f} [F{i}]" for i, f, p in view.lineup(e)) or NOT_VERIFIED] for e in ents]]))
    series = "\n\n".join(filter(None, [_monthly(view, m) for m in brief.metrics if m.display == "monthly"]))

    # 没有直接进表的冲突也要报出来：全局的政策数字，和按版本给的数字
    for m in brief.metrics:
        if m.unit == "text":
            continue
        if not m.per_entity:
            view.single(view.pick(None, m.name), m.label)
        elif m.versioned:
            for e in ents:
                for _, f, _ in view.lineup(e):
                    view.version_value(e, m.name, f.attribute)
    conflicts = list(dict.fromkeys(view.conflicts))
    if conflicts:
        parts.append("**Conflicting sources** (not used in calculations): " + "; ".join(conflicts))
    return Comparison("\n\n".join(parts), series, conflicts)


def insert_tables(markdown: str, comp: Comparison, brief: BriefingBrief) -> str:
    """把表格插到对应章节标题下面。表格不经过模型，模型改不了里面的数字。"""
    for section, block in ((brief.comparison_section, comp.price_tables), (brief.series_section, comp.sales_table)):
        if block:
            markdown = re.sub(rf"(?m)^## {re.escape(section)}[ \t]*$", lambda m: f"{m.group(0)}\n\n{block}\n", markdown, count=1)
    return markdown
