"""代码质检：事实表逐条检查，简报逐个数字溯源。

原则和 v1 一样：凡是能被客观判定的事，都不留给模型自述。
新的一点是，v1 只能检查“链接看起来像不像真的”，v2 能检查“这个页面到底有没有被打开过、
摘录是不是真的在页面里”，因为抓取记录和页面全文都在 MCP server 那边留了底。
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from src.marketing_crew.citation_check import FAKE_DOMAINS

from .compare import MONTH_RE, read_number, version_key
from .mcp_server import cache_key, normalize_url
from .models import BriefingBrief, Dimension, Fact, FactTable

SEVERE = "severe"
WARN = "warn"


@dataclass
class Issue:
    code: str
    severity: str
    message: str
    fact_index: int | None = None


@dataclass
class TableCheck:
    dimension: str
    issues: list[Issue] = field(default_factory=list)
    passed_facts: list[int] = field(default_factory=list)
    failed_facts: list[int] = field(default_factory=list)

    @property
    def n_severe(self) -> int:
        return sum(1 for i in self.issues if i.severity == SEVERE)

    @property
    def ok(self) -> bool:
        return self.n_severe == 0

    def to_dict(self) -> dict:
        d = asdict(self)
        d["n_severe"] = self.n_severe
        d["ok"] = self.ok
        return d


# ---------------------------------------------------------------- 审计与缓存


def load_fetched_urls(audit_path: Path, branch: str | None = None) -> set[str]:
    """从 MCP server 的审计日志里取出成功抓取的 URL。branch 为 None 时不区分分支。"""
    urls: set[str] = set()
    if not audit_path.exists():
        return urls
    for line in audit_path.read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if rec.get("tool") != "fetch_page" or not rec.get("ok"):
            continue
        if branch is not None and rec.get("branch") != branch:
            continue
        urls.add(rec.get("url", ""))
    return urls


def load_cached_text(cache_dir: Path, url: str) -> str | None:
    path = cache_dir / f"{cache_key(url)}.txt"
    return path.read_text(encoding="utf-8") if path.exists() else None


# ---------------------------------------------------------------- 文本工具

_WS_RE = re.compile(r"\s+")
# 不算数字的情况：前面紧挨字母或数字（L5、M03、F1），或后面紧跟单个大写字母（5S、6H、5X 这类型号）
_NUM_RE = re.compile(r"(?<![A-Za-z\d.])\d+(?:[.,]\d+)*(?![A-Z](?![A-Za-z]))")
# 单位标注，不是事实数字：(10k)、(RMB 10k)
_UNIT_NOTE_RE = re.compile(r"\b10k\b", re.IGNORECASE)


def squash(text: str) -> str:
    """比对摘录时去掉所有空白，并统一全角标点里最常见的几种。"""
    text = text.replace("，", ",").replace("：", ":").replace("（", "(").replace("）", ")")
    return _WS_RE.sub("", text)


_WRAP_MARKS = "“”‘’\"'「」『』"


def core_quote(quote: str) -> str:
    """去掉模型包在摘录最外层的引号，以及截断处自己补的一个句末标点；中间的字一个都不动。"""
    q = squash(quote).strip(_WRAP_MARKS)
    if q.endswith(("。", ";", "；", ",")):
        q = q[:-1]
    return q.strip(_WRAP_MARKS)


def numbers_in(text: str) -> set[str]:
    out = set()
    for m in _NUM_RE.findall(_UNIT_NOTE_RE.sub(" ", text or "")):
        n = m.replace(",", "")
        if "." in n:
            n = n.rstrip("0").rstrip(".") or "0"
        out.add(n)
    return out


# ---------------------------------------------------------------- 摘录撑不撑得起“值”

# 这些值等于没说。写在 value 里会被当成事实用掉，应该写进 gaps
_EMPTY_VALUE_RE = re.compile(
    r"n/?a|null|none|无|不明|不详|未知|-+|(?:未找到|未查到|查不到).*|(?:暂无|没有|尚无)(?:相关|具体|公开)*(?:信息|数据|资料)",
    re.IGNORECASE)
_TERM_RE = re.compile(r"[A-Za-z][A-Za-z0-9.\-]*[A-Za-z0-9]")
_UNIT_TERMS = {"mm", "cm", "km", "kw", "kwh", "ps", "nm", "tops", "dmips", "rmb"}
# 0.1 和 0.3 是用 2026-12-21 的17次运行（913条事实）看着数据定的，见 docs/v2_changelog.md
WEAK_OVERLAP = 0.1
TITLE_OVERLAP = 0.3


def is_empty_value(value: str) -> bool:
    v = value.strip().strip("。.")
    return not v or _EMPTY_VALUE_RE.fullmatch(v) is not None


def _bigrams(text: str) -> set[str]:
    t = re.sub(r"\W", "", squash(text)).lower()
    return {t[i:i + 2] for i in range(len(t) - 1)}


def overlap(value: str, quote: str) -> float:
    """“值”里相邻两字的组合，有多大比例在摘录里出现过。改写会拉低它，所以不能单独当裁判。"""
    v = _bigrams(value)
    return len(v & _bigrams(quote)) / len(v) if v else 1.0


_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def comparable(value: str, quote: str) -> bool:
    """值是中文、摘录里一个汉字都没有（泰语、英语网页），字面重合度没有意义。"""
    return not (_CJK_RE.search(value) and not _CJK_RE.search(quote))


def is_page_title(quote: str, page: str) -> bool:
    title = squash((page.split("\n") + ["", ""])[1])
    q = core_quote(quote)
    return len(title) >= 8 and (q in title or (title in q and len(q) < len(title) * 1.3))


def weak_support(fact: Fact) -> str | None:
    """摘录可能撑不起“值”的理由，没问题返回 None。会误报，只用来提醒人去看，不用来作废。"""
    known = squash(f"{fact.quote} {fact.entity}").lower()
    terms = sorted({t for t in _TERM_RE.findall(fact.value) if t.lower() not in known and t.lower() not in _UNIT_TERMS})
    if terms:
        return f"值里的 {terms} 在摘录里没有出现"
    if comparable(fact.value, fact.quote) and overlap(fact.value, fact.quote) < WEAK_OVERLAP:
        return "值和摘录几乎没有相同的字"
    return None


def _path_depth(url: str) -> int:
    return len([p for p in urlsplit(url).path.split("/") if p])


def _host(url: str) -> str:
    host = urlsplit(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


# ---------------------------------------------------------------- 事实表检查


def check_fact(fact: Fact, idx: int, entities: list[str], fetched: set[str], cache_dir: Path) -> list[Issue]:
    issues: list[Issue] = []
    url = (fact.source_url or "").strip()

    if not url.startswith(("http://", "https://")):
        return [Issue("missing_url", SEVERE, "没有有效的来源链接", idx)]

    host = _host(url)
    if host in FAKE_DOMAINS or any(host.endswith("." + d) for d in FAKE_DOMAINS):
        issues.append(Issue("fake_domain", SEVERE, f"占位域名 {host}", idx))

    if fact.entity not in entities:
        issues.append(Issue("entity_out_of_scope", SEVERE, f"“{fact.entity}”不在本维度范围 {entities} 内", idx))

    norm = normalize_url(url)
    if norm not in fetched:
        issues.append(Issue("not_fetched", SEVERE, f"{norm} 没有被 fetch_page 成功打开过，不能引用", idx))
    else:
        page = load_cached_text(cache_dir, url)
        quote = core_quote(fact.quote)
        if len(quote) < 8:
            issues.append(Issue("quote_too_short", SEVERE, "摘录太短，无法核对", idx))
        elif page is None or quote not in squash(page):
            issues.append(Issue("quote_not_found", SEVERE, "摘录在抓到的页面原文里找不到，必须逐字复制", idx))
        elif is_page_title(fact.quote, page) and overlap(fact.value, fact.quote) < TITLE_OVERLAP:
            # 语言不同时没法用字面判断标题里有没有这个意思，只提醒人看
            sev = SEVERE if comparable(fact.value, fact.quote) else WARN
            issues.append(Issue("title_as_evidence", sev, "摘录只是网页标题，标题里没有这个意思，要引用正文里的原句", idx))

    if is_empty_value(fact.value):
        issues.append(Issue("empty_value", SEVERE, "值是空的或者等于没查到，应该写进 gaps", idx))
    elif reason := weak_support(fact):
        issues.append(Issue("weak_support", WARN, reason, idx))

    value_nums = numbers_in(fact.value)
    missing = value_nums - numbers_in(fact.quote)
    if missing:
        issues.append(Issue("value_not_in_quote", SEVERE, f"值里的数字 {sorted(missing)} 在摘录里没有出现", idx))

    if _path_depth(url) == 0:
        issues.append(Issue("homepage_as_evidence", WARN, "用网站首页当证据，最好换成具体页面", idx))

    return issues


def check_metric(fact: Fact, idx: int, brief: BriefingBrief) -> list[Issue]:
    """代码要拿来做表的事实，必须读得出唯一一个数字。"""
    issues = []
    if fact.kind == "computed":
        issues.append(Issue("computed_by_model", SEVERE, "kind=computed 只能由代码生成", idx))
    if fact.label_en and not numbers_in(fact.label_en) <= numbers_in(fact.attribute):
        issues.append(Issue("bad_label", SEVERE, f"英文短名“{fact.label_en}”里有版本名没有的数字", idx))
    if not fact.metric:
        return issues
    m = brief.metric(fact.metric)
    if m is None:
        issues.append(Issue("bad_metric", SEVERE, f"没有 {fact.metric} 这个指标", idx))
        return issues
    if m.unit != "text" and read_number(fact, brief) is None:
        issues.append(Issue("bad_metric", SEVERE, f"{fact.metric} 的 value 必须只有一个带单位的数字，现在是“{fact.value}”", idx))
    if m.display == "monthly" and not MONTH_RE.match(fact.attribute.strip()):
        issues.append(Issue("bad_metric", SEVERE, f"{fact.metric} 的 attribute 只写月份，格式 2026-01，现在是“{fact.attribute}”", idx))
    return issues


def check_table(table: FactTable, entities: list[str], fetched: set[str], cache_dir: Path,
                brief: BriefingBrief | None = None, dim: Dimension | None = None) -> TableCheck:
    """brief 和 dim 给出这个维度要交哪些指标、要不要版本清单。不给就只做通用检查。"""
    need_lineup, need_metrics = (dim.need_lineup, dim.need_metrics) if dim else (False, [])
    result = TableCheck(dimension=table.dimension)
    for i, fact in enumerate(table.facts):
        issues = check_fact(fact, i, entities, fetched, cache_dir) + (check_metric(fact, i, brief) if brief else [])
        m = brief.metric(fact.metric) if brief else None
        versions = {version_key(f.attribute) for f in table.facts if f.kind == "lineup" and f.entity == fact.entity}
        if m and m.versioned and versions and version_key(fact.attribute) not in versions:
            issues.append(Issue("unknown_version", SEVERE, f"版本名“{fact.attribute}”和在售版本清单里的对不上，要一字不差", i))
        result.issues.extend(issues)
        if any(x.severity == SEVERE for x in issues):
            result.failed_facts.append(i)
        else:
            result.passed_facts.append(i)

    # 覆盖率：每个对象要么至少一条通过的事实，要么在 gaps 里明说查不到
    covered = {table.facts[i].entity for i in result.passed_facts}
    gap_text = " ".join(table.gaps)
    for ent in entities:
        if ent not in covered and ent not in gap_text:
            result.issues.append(Issue("uncovered_entity", SEVERE, f"“{ent}”既没有通过质检的事实，也没有在 gaps 里说明查不到"))
    if need_lineup:
        listed = {table.facts[i].entity for i in result.passed_facts if table.facts[i].kind == "lineup"}
        for ent in entities:
            if ent not in listed and not any(ent in g and "在售版本" in g for g in table.gaps):
                result.issues.append(Issue("missing_lineup", SEVERE,
                                           f"“{ent}”没有通过质检的在售版本清单（kind=lineup）。确实查不到就在 gaps 里写“{ent}：未找到在售版本清单”"))
    have = {(table.facts[i].metric, table.facts[i].entity) for i in result.passed_facts}
    for name in need_metrics:
        m = brief.metric(name)
        if m.per_entity:
            for ent in entities:
                if (name, ent) not in have and not any(ent in g and m.label in g for g in table.gaps):
                    result.issues.append(Issue("missing_metric", SEVERE,
                                               f"“{ent}”缺 metric={name}（{m.label}）。确实查不到就在 gaps 里写“{ent}：未找到{m.label}”"))
        elif not any(n == name for n, _ in have) and not any(m.label in g for g in table.gaps):
            result.issues.append(Issue("missing_metric", SEVERE, f"缺 metric={name}（{m.label}）。确实查不到就在 gaps 里写“未找到{m.label}”"))
    return result


def verified_facts(table: FactTable, check: TableCheck) -> list[Fact]:
    return [table.facts[i] for i in check.passed_facts]


# ---------------------------------------------------------------- 简报终检

_FACT_REF_RE = re.compile(r"\[F(\d+)\]")
# “ID. AURA”“ID. ERA”里的点不是句号
_SENT_SPLIT_RE = re.compile(r"(?<=[.!?。！？])(?<!ID\.)\s+")
_LIST_MARK_RE = re.compile(r"^\s*(?:[-*]|\d+[.)])\s+")
_LEADING_REFS_RE = re.compile(r"^(?:\[F\d+\]\s*)+")
# 版本号常和字母连写（CEA1.4），简报里会写成 CEA 1.4。只认带小数点的，L5、M03 这类型号不算
_GLUED_VERSION_RE = re.compile(r"(?<=[A-Za-z])\d+\.\d+")
_HALF_PCT_RE = re.compile(r"(?<![\d.])50\s*(?:%|percent\b|per cent\b)", re.IGNORECASE)
_SCALE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:thousand|million|k)\b", re.IGNORECASE)
# 不当作事实数字的：年份、列表序号、F 编号
_YEAR_RE = re.compile(r"^(19|20)\d\d$")


@dataclass
class BriefingCheck:
    issues: list[Issue] = field(default_factory=list)
    n_numbers: int = 0
    n_traced: int = 0
    weak_refs: list[int] = field(default_factory=list)  # 终稿引用了、但摘录可能撑不起来的 F 编号，要人看

    @property
    def ok(self) -> bool:
        return not any(i.severity == SEVERE for i in self.issues)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["ok"] = self.ok
        return d

    def feedback(self) -> str:
        return "\n".join(f"- [{i.code}] {i.message}" for i in self.issues if i.severity == SEVERE)


def split_sentences(markdown: str) -> list[str]:
    """按行再按句切。句号后面紧跟的引用（“... 1.30. [F1][F2] Next”）归前一句。"""
    out: list[str] = []
    for line in markdown.splitlines():
        parts: list[str] = []
        for part in _SENT_SPLIT_RE.split(_LIST_MARK_RE.sub("", line)):
            refs = _LEADING_REFS_RE.match(part)
            if refs and parts:
                parts[-1] += " " + refs.group().strip()
                part = part[refs.end():]
            if part.strip():
                parts.append(part)
        out.extend(parts)
    return out


def _scale_errors(text: str, facts: list[Fact]) -> list[str]:
    """事实里是“n万”，简报写成 n thousand / n k / n million：数字对得上，金额差了好几倍。"""
    source = squash(" ".join(f"{f.value} {f.quote}" for f in facts))
    bad = []
    for n in _SCALE_RE.findall(_UNIT_NOTE_RE.sub(" ", text)):
        if re.search(rf"(?<![\d.]){re.escape(n)}(?:[-~–—至到]\d+(?:\.\d+)?)?万", source):
            bad.append(n)
    return bad


def _fact_number_pool(fact: Fact) -> set[str]:
    """事实里的数字；带“万”的再补一份换算成个位的写法（10.99万 = 109900），英文简报常这么写。"""
    pool = numbers_in(fact.value) | numbers_in(fact.quote)
    if fact.kind == "computed":  # 版本名由代码从核对过的清单里带过来，里面的数字（510 Max）可以引用
        pool |= numbers_in(fact.attribute) | numbers_in(fact.label_en)
    for m in _GLUED_VERSION_RE.findall(f"{fact.value} {fact.quote}"):
        pool |= numbers_in(m)
    if "万" in fact.value or "万" in fact.quote:
        for n in list(pool):
            try:
                pool.add(str(int(round(float(n) * 10000))))
            except ValueError:
                pass
    return pool


_CALC_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*([-−+×x*/÷])\s*(\d+(?:\.\d+)?)\s*=\s*(\d+(?:\.\d+)?)"
)


def _verified_calcs(text: str, pool: set[str]) -> tuple[set[str], list[str]]:
    """句子里显式写出的算式（a - b = c）：a、b 必须来自事实，c 必须算对。返回 (新增可用数字, 错误)。"""
    derived: set[str] = set()
    errors: list[str] = []
    for a, op, b, c in _CALC_RE.findall(text.replace(",", "")):
        x, y, z = float(a), float(b), float(c)
        val = {"-": x - y, "−": x - y, "+": x + y, "×": x * y, "x": x * y, "*": x * y,
               "/": x / y if y else None, "÷": x / y if y else None}[op]
        if val is None or abs(val - z) > max(0.051, abs(val) * 0.005):
            errors.append(f"{a}{op}{b}={c} 算错了")
            continue
        missing = numbers_in(a) | numbers_in(b)
        missing -= pool
        if missing:
            errors.append(f"算式里的 {sorted(missing)} 不在引用的事实里")
            continue
        derived |= numbers_in(c)
    return derived, errors


def omitted_versions(markdown: str, facts: list[Fact]) -> list[int]:
    """在售版本清单里，哪些版本终稿没提到，返回 F 编号。

    引用了这一条，或者某句引用了同一对象的事实并写出这个版本的价格，都算提到。
    价格相同但说的是别的对象，不算。"""
    seen_refs: set[int] = set()
    seen_prices: dict[str, set[str]] = {}
    for sent in split_sentences(markdown):
        refs = {int(r) for r in _FACT_REF_RE.findall(sent) if 1 <= int(r) <= len(facts)}
        seen_refs |= refs
        nums = numbers_in(_FACT_REF_RE.sub("", sent))
        for r in refs:
            seen_prices.setdefault(facts[r - 1].entity, set()).update(nums)
    return [i for i, f in enumerate(facts, 1) if f.kind == "lineup" and i not in seen_refs
            and not (numbers_in(f.value) and numbers_in(f.value) <= seen_prices.get(f.entity, set()))]


REC_HEADING = "Recommendations"
REC_CONDITION = "Does not hold if"
REC_NONE = "Evidence is insufficient for a recommendation"


def check_recommendations(markdown: str, facts: list[Fact]) -> list[Issue]:
    """建议不限条数，只查每条有没有依据、有没有写不成立的条件。建议好不好，代码判断不了。

    一条都没有时，必须明说证据不足。"""
    m = re.search(rf"(?ms)^##\s*{REC_HEADING}\s*$(.*?)(?=^##\s|\Z)", markdown)
    body = m.group(1).strip() if m else ""
    items = [x.strip() for x in re.split(r"(?m)^(?:[-*]|\d+[.)])\s+", body)[1:]]
    if not items:
        if REC_NONE.lower() in body.lower():
            return []
        return [Issue("rec_empty", SEVERE, f"Recommendations 里没有建议。证据不够就写“{REC_NONE}.”并说明缺什么")]
    issues = []
    for item in items:
        if not any(1 <= int(r) <= len(facts) for r in _FACT_REF_RE.findall(item)):
            issues.append(Issue("rec_no_evidence", SEVERE, f"这条建议没有引用事实：{item[:120]}"))
        if REC_CONDITION.lower() not in item.lower():
            issues.append(Issue("rec_no_condition", SEVERE, f"这条建议没有写“{REC_CONDITION}”：{item[:120]}"))
    return issues


def check_briefing(markdown: str, facts: list[Fact], required_sections: list[str], tables: str = "") -> BriefingCheck:
    """每个带数字的句子都要引用 [F编号]，数字要能在被引用的事实里找到。

    tables 是代码生成的表格，数字直接取自事实，不用再查；表里列出的版本算已经提到。"""
    result = BriefingCheck()

    if not facts:
        # 没有事实时，简报里没有数字，数字溯源会全部“通过”，但这份简报没有内容可信
        result.issues.append(Issue("no_verified_facts", SEVERE, "没有任何通过质检的事实，简报不能算合格"))

    for sec in required_sections:
        if sec.lower() not in markdown.lower():
            result.issues.append(Issue("missing_section", SEVERE, f"缺少必需章节“{sec}”"))

    for ref in set(_FACT_REF_RE.findall(markdown)):
        if not (1 <= int(ref) <= len(facts)):
            result.issues.append(Issue("unknown_fact_ref", SEVERE, f"引用了不存在的 [F{ref}]"))

    for n in omitted_versions(f"{markdown}\n{tables}", facts):
        f = facts[n - 1]
        result.issues.append(Issue("lineup_omitted", SEVERE,
                                   f"在售版本没有提到：{f.entity} {f.attribute}，{f.value} [F{n}]。写进价格部分，或者在 Data Gaps 里点名并引用"))

    cited = {int(r) for r in _FACT_REF_RE.findall(markdown)}
    result.weak_refs = [n for n in sorted(cited) if 1 <= n <= len(facts) and facts[n - 1].kind != "computed" and weak_support(facts[n - 1])]

    for sent in split_sentences(markdown):
        if sent.lstrip().startswith("#"):
            continue
        refs = [int(r) for r in _FACT_REF_RE.findall(sent) if 1 <= int(r) <= len(facts)]
        body = _FACT_REF_RE.sub("", sent)
        nums = {n for n in numbers_in(body) if not _YEAR_RE.match(n)}
        if not nums:
            continue
        result.n_numbers += len(nums)
        if not refs:
            result.issues.append(Issue("uncited_number", SEVERE, f"这句有数字但没有引用事实：{sent.strip()[:120]}"))
            continue
        pool: set[str] = set()
        for r in refs:
            pool |= _fact_number_pool(facts[r - 1])
        derived, calc_errors = _verified_calcs(body, pool)
        for err in calc_errors:
            result.issues.append(Issue("bad_calculation", SEVERE, f"{err}：{sent.strip()[:120]}"))
        for n in _scale_errors(body, [facts[r - 1] for r in refs]):
            result.issues.append(Issue("wrong_unit", SEVERE, f"{n} 在事实里的单位是“万”，不能写成 thousand、k 或 million：{sent.strip()[:120]}"))
        pool |= derived
        # “减半”就是 50%。只认这个词，而且简报里必须写成百分比
        if _HALF_PCT_RE.search(body) and any("减半" in f"{facts[r - 1].value}{facts[r - 1].quote}" for r in refs):
            pool.add("50")
        missing = nums - pool
        result.n_traced += len(nums) - len(missing)
        if missing:
            result.issues.append(Issue("number_not_in_fact", SEVERE, f"数字 {sorted(missing)} 在引用的事实里找不到：{sent.strip()[:120]}"))
    return result
