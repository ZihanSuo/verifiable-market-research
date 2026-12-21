"""代码生成的核心对比：价格、续航、领航辅助、到手价、月销量。模型只解读，不碰计算。

研究员给关键事实打上 metric 标记，代码据此取数。标记错了、数字读不出来、版本名对不上清单，
都会在分支质检时返工（checks.check_table）。同一项有互相冲突的数字时不挑一个用，直接标出来。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .models import BriefingBrief, Fact

NOT_VERIFIED = "Not verified"


@dataclass(frozen=True)
class Metric:
    label: str  # gaps 里用的中文名
    how: str  # 写给研究员的说明
    unit: str  # wan 金额、pct 百分比、num 普通数字、text 只要有文字
    per_entity: bool = True
    versioned: bool = False  # attribute 必须是在售版本清单里的版本名


METRICS: dict[str, Metric] = {
    "offer_price": Metric("限时价", "某个版本现在的限时价或权益价，每个版本一条。attribute 写版本名，和在售版本清单里的一字不差；value 只写价格。必须置换旧车才能享受的，needs_trade_in 填 true。已经过期的不算", "wan", versioned=True),
    "range_ev": Metric("CLTC纯电续航", "CLTC纯电续航，value 只写一个数字，例如“580km”。各版本不同就分条写", "num"),
    "nav_from": Metric("领航辅助起配版本", "支持高速或城市领航辅助的最便宜在售版本。attribute 写版本名，和在售版本清单里的一字不差；value 写支持的场景。全系都没有就写进 gaps", "text", versioned=True),
    "monthly_sales": Metric("月销量", "单个车型一个自然月的销量，每个月一条，尽量查最近6个月。attribute 只写月份，格式 2026-01；value 只写数量。家族或品牌合计不要打这个标记", "num"),
    "vat_rate": Metric("汽车增值税税率", "乘用车销售适用的增值税税率", "pct", per_entity=False),
    "tax_rate": Metric("车辆购置税税率", "车辆购置税法定税率", "pct", per_entity=False),
    "tax_relief": Metric("新能源购置税减征比例", "现在购买新能源乘用车，购置税减征的比例，例如“减半征收”。value 不要写上限和日期", "pct", per_entity=False),
    "relief_cap": Metric("新能源购置税减税上限", "现在每辆新能源乘用车的购置税减税上限，value 只写金额", "wan", per_entity=False),
    "subsidy_rate": Metric("全国置换更新补贴比例", "现行全国汽车置换更新补贴，买新能源乘用车按车价补贴的比例。不是报废更新", "pct", per_entity=False),
    "subsidy_cap": Metric("全国置换更新补贴上限", "现行全国汽车置换更新补贴，买新能源乘用车的金额上限。不是报废更新", "wan", per_entity=False),
}
POLICY = ("vat_rate", "tax_rate", "tax_relief", "relief_cap", "subsidy_rate", "subsidy_cap")
MONTH_RE = re.compile(r"^20\d\d-(0[1-9]|1[0-2])$")
_NUM = r"\d+(?:,\d{3})*(?:\.\d+)?"
_CN = {c: i for i, c in enumerate("零一二三四五六七八九")}


def metric_instructions(names: list[str]) -> str:
    lines = ["本维度的下面几项要给代码做对比表用。对应的事实除了照常写，还要填 \"metric\"，其他事实的 metric 留空："]
    lines += [f"- {n}（{METRICS[n].label}）：{METRICS[n].how}。" for n in names]
    lines.append("每个车型的每一项都要有，政策类的项全表有一条就行。查不到就在 gaps 里写“车型名：未找到” 加上括号里的名称，政策类写“未找到” 加名称。"
                 "带 metric 的 value 只能有一个数字，不要写区间。")
    return "\n".join(lines)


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


def read_number(fact: Fact) -> float | None:
    """按 metric 的单位读出数字。金额统一成万元。读不出唯一一个数字就返回 None，不猜。"""
    unit = METRICS[fact.metric].unit if fact.metric else "wan"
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
    if unit == "wan":
        return nums[0] if "万" in v else nums[0] / 10000 if "元" in v and nums[0] >= 1000 else None
    return nums[0]


def version_key(name: str) -> str:
    return re.sub(r"\s", "", name).lower()


# ---------------------------------------------------------------- 到手价


def purchase_tax(price: float, vat: float, rate: float, relief_share: float, relief_cap: float) -> float:
    """价格含增值税，单位万元。先剔除增值税再乘税率，减免封顶。"""
    full = price / (1 + vat) * rate
    return full - min(full * relief_share, relief_cap)


def subsidy(price: float, share: float, cap: float) -> float:
    return min(price * share, cap)


@dataclass
class Comparison:
    price_tables: str = ""
    sales_table: str = ""
    conflicts: list[str] | None = None

    @property
    def text(self) -> str:
        return "\n\n".join(t for t in (self.price_tables, self.sales_table) if t)


class _View:
    """按车型和指标取事实。编号就是简报里的 F 编号。"""

    def __init__(self, brief: BriefingBrief, facts: list[Fact]):
        self.brief, self.facts = brief, facts
        self.conflicts: list[str] = []

    def pick(self, entity: str | None, metric: str) -> list[tuple[int, Fact]]:
        return [(i, f) for i, f in enumerate(self.facts, 1) if f.metric == metric and entity in (None, f.entity)]

    def lineup(self, entity: str) -> list[tuple[int, Fact, float]]:
        rows = [(i, f, read_number(f)) for i, f in enumerate(self.facts, 1) if f.kind == "lineup" and f.entity == entity]
        return sorted((r for r in rows if r[2] is not None), key=lambda r: r[2])

    def single(self, items: list[tuple[int, Fact]], what: str) -> tuple[int, Fact, float] | None:
        """同一项有不同数字就不用，记进冲突。"""
        read = [(i, f, read_number(f)) for i, f in items]
        read = [r for r in read if r[2] is not None]
        if len({r[2] for r in read}) > 1:
            self.conflicts.append(f"{what}: " + ", ".join(f"{r[2]:g} [F{r[0]}]" for r in read))
            return None
        return read[0] if read else None

    def name(self, entity: str) -> str:
        return self.brief.names_en.get(entity, entity)

    def offer(self, entity: str, version: str) -> tuple[int, Fact, float] | None:
        items = [(i, f) for i, f in self.pick(entity, "offer_price") if version_key(f.attribute) == version_key(version)]
        return self.single(items, f"{self.name(entity)} {version} offer price")


def label(f: Fact) -> str:
    return f.label_en or f.attribute


def full_name(car: str, version: str) -> str:
    """车名和版本名拼在一起，车名结尾和版本开头重复的词只留一个（Qin PLUS EV + EV 505KM）。"""
    words = version.split()
    if len(words) > 1 and car.split()[-1].lower() == words[0].lower():
        words = words[1:]
    return " ".join([car, *words])


def _policy(view: _View) -> dict[str, tuple[int, float]] | None:
    out = {}
    for m in POLICY:
        got = view.single(view.pick(None, m), METRICS[m].label)
        if got is None:
            return None
        out[m] = (got[0], got[2])
    return out


def computed_facts(brief: BriefingBrief, facts: list[Fact]) -> list[Fact]:
    """每个有限时价的版本、每个车型最便宜的版本、领航辅助起配版本，各算一个到手价。

    政策参数缺一项或有冲突就全部不算。结果作为 kind=computed 的事实接在后面，简报能像普通事实一样引用。"""
    view = _View(brief, facts)
    pol = _policy(view)
    if pol is None:
        return []
    p = {k: v for k, (_, v) in pol.items()}
    refs = "".join(f"[F{i}]" for i in sorted({i for i, _ in pol.values()}))
    out: list[Fact] = []
    for ent in brief.entities:
        lineup = view.lineup(ent)
        nav = {version_key(f.attribute) for _, f in view.pick(ent, "nav_from")}
        for pos, (i, f, listed) in enumerate(lineup):
            offers = [x for x in view.pick(ent, "offer_price") if version_key(x[1].attribute) == version_key(f.attribute)]
            offer = view.offer(ent, f.attribute)
            if offers and offer is None:
                continue  # 限时价冲突，不算
            if not offer and pos and version_key(f.attribute) not in nav:
                continue
            for trade_in in (False, True):
                use = offer if offer and (trade_in or not offer[1].needs_trade_in) else (i, f, listed)
                price = use[2]
                tax = purchase_tax(price, p["vat_rate"] / 100, p["tax_rate"] / 100, p["tax_relief"] / 100, p["relief_cap"])
                sub = subsidy(price, p["subsidy_rate"] / 100, p["subsidy_cap"]) if trade_in else 0.0
                basis = "offer price" if use is offer else "list price"
                out.append(Fact(
                    entity=ent, kind="computed", source_type="other", source_url="", label_en=label(f),
                    attribute=f"到手价（{'置换旧车' if trade_in else '不置换'}）：{f.attribute}", value=f"{price + tax - sub:.2f}万元",
                    quote=f"{basis} {price:.2f} [F{use[0]}] + purchase tax {tax:.2f} - national trade-in subsidy {sub:.2f} {refs}"))
    return out


# ---------------------------------------------------------------- 表格


def _table(rows: list[list[str]]) -> str:
    rows = [[c.replace("|", "/") for c in r] for r in rows]
    return "\n".join("| " + " | ".join(r) + " |" for r in [rows[0], ["---"] * len(rows[0]), *rows[1:]])


def _span(items: list[tuple[int, Fact, float]], unit: str = "", digits: int = 2) -> str:
    """最小到最大，并引用两端的事实。"""
    if not items:
        return NOT_VERIFIED
    lo, hi = min(items, key=lambda r: r[2]), max(items, key=lambda r: r[2])
    fmt = lambda x: f"{x:.{digits}f}"
    if lo[2] == hi[2]:
        return f"{fmt(lo[2])}{unit} [F{lo[0]}]"
    return f"{fmt(lo[2])} to {fmt(hi[2])}{unit} [F{lo[0]}][F{hi[0]}]"


def build_comparison(brief: BriefingBrief, facts: list[Fact]) -> Comparison:
    view = _View(brief, facts)
    ents = brief.entities
    if not any(f.metric or f.kind == "lineup" for f in facts):
        return Comparison(conflicts=[])

    offers, ranges, navs = [], [], []
    for e in ents:
        got = [(i, f, read_number(f)) for i, f in view.pick(e, "offer_price")]
        got = [g for g in got if g[2] is not None]
        note = ", trade-in required" if got and all(f.needs_trade_in for _, f, _ in got) else ""
        offers.append(_span(got) + note)
        rng = [(i, f, read_number(f)) for i, f in view.pick(e, "range_ev")]
        ranges.append(_span([r for r in rng if r[2] is not None], " km", 0))
        nav_keys = {version_key(f.attribute): i for i, f in view.pick(e, "nav_from")}
        hit = [(i, f, p) for i, f, p in view.lineup(e) if version_key(f.attribute) in nav_keys]
        navs.append(f"{label(hit[0][1])}, {hit[0][2]:.2f} [F{hit[0][0]}][F{nav_keys[version_key(hit[0][1].attribute)]}]" if hit else NOT_VERIFIED)
    parts = ["**Core comparison** (prices in RMB 10k)\n\n" + _table([
        ["", *[view.name(e) for e in ents]],
        ["List price", *[_span(view.lineup(e)) for e in ents]],
        ["Current offer", *offers],
        ["CLTC electric range", *ranges],
        ["Navigation assistance starts at (list price)", *navs]])]

    paid: dict[tuple[str, str], dict[bool, str]] = {}
    for i, f in enumerate(facts, 1):
        if f.kind == "computed":
            paid.setdefault((f.entity, label(f)), {})["置换旧车" in f.attribute] = f"{f.value.removesuffix('万元')} [F{i}]"
    if paid:
        parts.append("**Estimated price paid** (RMB 10k, calculated by code: price plus purchase tax, minus the national trade-in subsidy. "
                     "Excludes insurance, registration and local subsidies. Assumes offers and the subsidy can be combined.)\n\n"
                     + _table([["Version", "No trade-in", "With trade-in"],
                               *[[full_name(view.name(e), v), c.get(False, NOT_VERIFIED), c.get(True, NOT_VERIFIED)] for (e, v), c in paid.items()]]))
    parts.append("**All versions on sale** (list price, RMB 10k)\n\n" + _table([
        ["Vehicle", "Versions"],
        *[[view.name(e), "; ".join(f"{label(f)} {p:.2f} [F{i}]" for i, f, p in view.lineup(e)) or NOT_VERIFIED] for e in ents]]))

    sales = [(i, f) for i, f in view.pick(None, "monthly_sales") if MONTH_RE.match(f.attribute.strip())]
    table = ""
    if sales:
        months = sorted({f.attribute.strip() for _, f in sales})[-8:]
        rows, missing = [["Units per month", *months]], []
        for e in ents:
            cells = []
            for m in months:
                got = view.single([(i, f) for i, f in sales if f.entity == e and f.attribute.strip() == m], f"{view.name(e)} sales {m}")
                cells.append(f"{got[2]:,.0f} [F{got[0]}]" if got else "n/a")
            if set(cells) == {"n/a"}:
                missing.append(view.name(e))
            else:
                rows.append([view.name(e), *cells])
        table = _table(rows) + (f"\n\nNo verified monthly data for {', '.join(missing)}." if missing else "")
    _policy(view)
    for e in ents:
        for _, f, _ in view.lineup(e):
            view.offer(e, f.attribute)
    conflicts = list(dict.fromkeys(view.conflicts))
    if conflicts:
        parts.append("**Conflicting sources** (not used in calculations): " + "; ".join(conflicts))
    return Comparison("\n\n".join(parts), table, conflicts)


def insert_tables(markdown: str, comp: Comparison) -> str:
    """把表格插到对应章节标题下面。表格不经过模型，模型改不了里面的数字。"""
    for heading, block in (("## Price and Specs", comp.price_tables), ("## Market Reaction and Sales", comp.sales_table)):
        if block:
            markdown = re.sub(rf"(?m)^{re.escape(heading)}[ \t]*$", lambda m: f"{m.group(0)}\n\n{block}\n", markdown, count=1)
    return markdown
