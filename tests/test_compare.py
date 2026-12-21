"""代码生成的对比表、到手价、销量表，以及不限条数的建议检查。不联网、不调模型。数字是编的。"""

from __future__ import annotations

import pytest
from docx import Document

from src.briefing_flow.checks import check_briefing, check_metric, check_recommendations, check_table
from src.briefing_flow.calculators import CnNevPricePaid
from src.briefing_flow.compare import build_comparison, computed_facts, insert_tables
from src.briefing_flow.compare import read_number as _read
from src.briefing_flow.export import to_docx
from src.briefing_flow.flow import BriefingFlow, validate_plan
from src.briefing_flow.models import BriefingBrief, Dimension, Fact, FactTable, PlannedDimension, ResearchPlan
from tests.car import CAR, REQUIRED_SECTIONS

A, B = "甲车", "乙车"
POLICY = CnNevPricePaid.POLICY
# 借用汽车 brief 的指标和用词，只换车型，数字是编的
BRIEF = CAR.model_copy(update=dict(case_id="c", target=A, competitors=[B], references=[], names_en={A: "Car A", B: "Car B"},
                                   dimensions=[Dimension(key="k", name="k", need_lineup=True)]))


def read_number(f):
    return _read(f, BRIEF)


def F(entity=A, attribute="a", value="v", **kw) -> Fact:
    return Fact(entity=entity, attribute=attribute, value=value, quote=kw.pop("quote", value), source_url="https://x.cn/a/1", **kw)


POL = [F(metric="vat_rate", value="13%"), F(metric="tax_rate", value="百分之十"), F(metric="tax_relief", value="减半征收"),
       F(metric="relief_cap", value="15000元"), F(metric="subsidy_rate", value="8%"), F(metric="subsidy_cap", value="1.5万元")]
CARS = [
    F(kind="lineup", attribute="低配", value="22.60万元", label_en="Base"),
    F(kind="lineup", attribute="高配", value="45.20万元", label_en="Top"),
    F(B, kind="lineup", attribute="唯一版", value="22.60万元", label_en="Only"),
    F(B, metric="offer_price", attribute="唯一版", value="20.00万元", needs_trade_in=True),
    F(metric="nav_from", attribute="高配", value="高速领航辅助"),
    F(metric="range_ev", attribute="全系", value="580km"),
    F(metric="monthly_sales", attribute="2026-01", value="1,200辆"), F(metric="monthly_sales", attribute="2026-02", value="900辆"),
]


@pytest.mark.parametrize("metric,value,want", [
    ("vat_rate", "13%", 13), ("tax_rate", "税率为百分之十", 10), ("tax_rate", "百分之十二", 12), ("tax_relief", "减半征收", 50),
    ("tax_relief", "减征", None), ("subsidy_rate", "8%或12%", None), ("offer_price", "10.99万元", 10.99),
    ("offer_price", "109,900元", 10.99), ("offer_price", "10.99-12.99万元", None), ("offer_price", "10.99", None),
    ("range_ev", "580km", 580), ("monthly_sales", "14,197辆", 14197),
])
def test_read_number(metric, value, want):
    got = read_number(F(metric=metric, value=value))
    assert got == (pytest.approx(want) if want is not None else None)


def test_price_paid_uses_the_right_price_and_formula():
    got = {(f.entity, f.attribute): f.value for f in computed_facts(BRIEF, POL + CARS)}
    assert got[(A, "到手价（不置换）：低配")] == "23.60万元"  # 22.6/1.13*10%=2，减半
    assert got[(A, "到手价（置换旧车）：低配")] == "22.10万元"  # 再减封顶的1.5
    assert got[(A, "到手价（不置换）：高配")] == "47.70万元"  # 税4，减半是2，封顶只减1.5
    assert got[(B, "到手价（不置换）：唯一版")] == "23.60万元"  # 限时价要置换，不置换只能按指导价
    assert got[(B, "到手价（置换旧车）：唯一版")] == "19.38万元"  # 8%是1.6，封顶只减1.5


@pytest.mark.parametrize("drop", POLICY)
def test_no_price_paid_when_any_policy_number_is_missing(drop):
    assert computed_facts(BRIEF, [f for f in POL if f.metric != drop] + CARS) == []


def test_conflicting_numbers_are_flagged_and_not_used():
    facts = POL + CARS + [F(metric="subsidy_rate", value="12%")]
    assert computed_facts(BRIEF, facts) == []
    assert "12 [F15]" in build_comparison(BRIEF, facts).conflicts[0]
    facts = POL + CARS + [F(B, metric="offer_price", attribute="唯一版", value="19.00万元")]
    assert not any(f.entity == B for f in computed_facts(BRIEF, facts))


def test_tables_show_values_citations_and_gaps():
    facts = POL + CARS
    facts = facts + computed_facts(BRIEF, facts)
    comp = build_comparison(BRIEF, facts)
    assert "| List price | 22.60 to 45.20 [F7][F8] | 22.60 [F9] |" in comp.price_tables
    assert "20.00 [F10], trade-in required" in comp.price_tables
    assert "| CLTC electric range | 580 km [F12] | Not verified |" in comp.price_tables
    assert "Top, 45.20 [F8][F11]" in comp.price_tables
    assert "| Car A | 1,200 [F13] | 900 [F14] |" in comp.sales_table and "No verified monthly data for Car B." in comp.sales_table
    md = insert_tables("## Price and Specs\nText.\n\n## Market Reaction and Sales\nMore.", comp, BRIEF)
    assert md.index("Core comparison") < md.index("Text.") < md.index("Units per month") < md.index("More.")


def test_computed_number_can_be_cited_and_version_table_covers_lineup():
    facts = POL + CARS
    facts = facts + computed_facts(BRIEF, facts)
    n = next(i for i, f in enumerate(facts, 1) if f.value == "23.60万元")
    body = "\n".join(f"## {s}\n" for s in REQUIRED_SECTIONS)
    ok = f"A buyer pays RMB 23.60 (10k) [F{n}].\n{body}"
    assert "lineup_omitted" in {i.code for i in check_briefing(ok, facts, REQUIRED_SECTIONS).issues}
    res = check_briefing(ok, facts, REQUIRED_SECTIONS, build_comparison(BRIEF, facts).text)
    assert res.ok and res.weak_refs == []
    assert not check_briefing(ok.replace("23.60", "23.10"), facts, REQUIRED_SECTIONS, "").ok


@pytest.mark.parametrize("fact,code", [
    (F(metric="offer_price", value="10.99-12.99万元"), "bad_metric"), (F(metric="nope"), "bad_metric"),
    (F(metric="monthly_sales", attribute="6月", value="900辆"), "bad_metric"),
    (F(kind="computed"), "computed_by_model"), (F(kind="lineup", attribute="低配", value="9万", label_en="Base 520"), "bad_label"),
])
def test_unusable_tags_are_rejected(fact, code):
    assert code in {i.code for i in check_metric(fact, 0, BRIEF)}


def test_missing_metric_and_version_name(tmp_path):
    t = FactTable(dimension="d", facts=[F(kind="lineup", attribute="低配", value="9万"), F(metric="offer_price", attribute="低配版", value="8万")])
    codes = [i.code for i in check_table(t, [A], set(), tmp_path, brief=BRIEF, dim=Dimension(key="k", name="k", need_metrics=["range_ev", "vat_rate"])).issues]
    assert "unknown_version" in codes and codes.count("missing_metric") == 2
    t.gaps = [f"{A}：未找到CLTC纯电续航", "未找到汽车增值税税率"]
    assert "missing_metric" not in [i.code for i in check_table(t, [A], set(), tmp_path, brief=BRIEF, dim=Dimension(key="k", name="k", need_metrics=["range_ev", "vat_rate"])).issues]


def test_null_optional_fields_do_not_void_the_table():
    assert F(metric=None, label_en=None, needs_trade_in=None) == F()


def test_planner_cannot_drop_a_car_from_comparison_dimensions():
    b = BRIEF.model_copy(deep=True)
    b.dimensions = [Dimension(key="p", name="p", need_metrics=["range_ev"]), Dimension(key="q", name="q", need_metrics=["vat_rate"])]
    plan = ResearchPlan(dimensions=[PlannedDimension(key=k, questions=["q"], entities=[A]) for k in "pq"])
    assert [d.entities for d in validate_plan(b, plan).dimensions] == [[A, B], [A]]


GOOD = "- **Extend the offer.** The gap is small [F1]. Does not hold if the rival cuts its price."


def _rec(body):
    return [i.code for i in check_recommendations(f"## Data Gaps\nx\n\n## Recommendations\n{body}", [F()])]


@pytest.mark.parametrize("n", [1, 2, 7])
def test_any_number_of_grounded_recommendations_is_fine(n):
    assert _rec("\n".join([GOOD] * n)) == []


def test_recommendation_rules():
    assert _rec("Evidence is insufficient for a recommendation. Sales data is missing.") == []
    assert _rec("") == ["rec_empty"] and _rec("We should act.") == ["rec_empty"]
    assert _rec("- **Act.** Does not hold if x.") == ["rec_no_evidence"]
    assert _rec("- **Act.** Because [F9]. Does not hold if x.") == ["rec_no_evidence"]
    assert _rec(f"{GOOD}\n- **Act.** Because [F1].") == ["rec_no_condition"]
    assert _rec("- **Act.** Because [F1].\n  Does not hold if\n  the rival moves.") == []


def test_flow_inserts_tables_and_exports_word(tmp_path):
    def synth(brief, facts, gaps, feedback):
        return "\n".join(f"## {s}\n" for s in REQUIRED_SECTIONS) + GOOD

    b = BRIEF.model_copy(deep=True)
    b.dimensions = [Dimension(key="k", name="k")]
    flow = BriefingFlow(b, tmp_path / "run", synthesizer=synth, settings={"max_branch_retries": 0, "max_briefing_rewrites": 0, "max_parallel": 1},
                        planner=lambda b: ResearchPlan(dimensions=[PlannedDimension(key="k", questions=["q"], entities=[A, B])]),
                        researcher=lambda *a: FactTable(dimension="k"))
    # 质检要真实网页，这里直接换掉分支结果，只测分支之后的部分
    import src.briefing_flow.flow as fl
    from src.briefing_flow.checks import TableCheck
    table = FactTable(dimension="k", facts=POL + CARS)
    old, fl.run_branch = fl.run_branch, lambda *a, **k: fl.BranchResult("k", table, TableCheck("k", passed_facts=list(range(len(table.facts)))), [{"attempt": 0}])
    try:
        s = flow.kickoff()
    finally:
        fl.run_branch = old
    assert s["briefing_ok"] and s["verified_facts"] == 14 and s["computed_facts"] == 6 and s["conflicts"] == []
    md = (tmp_path / "run" / "briefing.md").read_text()
    assert "Core comparison" in md and "Core comparison" not in (tmp_path / "run" / "briefing_try0.md").read_text()

    facts = POL + CARS
    to_docx(md, facts + computed_facts(b, facts), tmp_path / "o.docx", "T")
    doc = Document(str(tmp_path / "o.docx"))
    text = "\n".join(p.text for p in doc.paragraphs)
    assert len(doc.tables) == 4 and "[F" not in text and "[1]" in text
    assert "[calc]" in doc.tables[1].cell(1, 1).text and "[F" not in doc.tables[1].cell(1, 1).text


def test_fullwidth_percent_is_read():
    assert read_number(F(metric="vat_rate", value="13％")) == 13


def test_version_name_number_is_traced_only_for_computed_facts():
    """2026-12-21 tiered 终稿只因为“M03 510 Max”里的510不合格，510是到手价那条事实的版本名。"""
    lineup = [F(kind="lineup", attribute="510 长续航 Max", value="22.60万元", quote="510长续航Max 22.60万元", label_en="510 Max")]
    facts = POL + lineup
    facts = facts + computed_facts(BRIEF, facts)
    n = next(i for i, f in enumerate(facts, 1) if f.kind == "computed")
    sections = "\n".join(f"## {s}\n" for s in REQUIRED_SECTIONS)
    tables = build_comparison(BRIEF, facts).text
    assert check_briefing(f"The 510 Max costs 23.60 [F{n}].\n{sections}", facts, REQUIRED_SECTIONS, tables).ok
    assert not check_briefing(f"The 520 Max costs 23.60 [F{n}].\n{sections}", facts, REQUIRED_SECTIONS, tables).ok
    plain = [F(attribute="510 Max", value="快充", quote="支持快充")]  # 普通事实的属性名没核对过，不能当来源
    assert not check_briefing(f"It has 510 [F1].\n{sections}", plain, REQUIRED_SECTIONS).ok


def test_table_does_not_repeat_the_word_ev():
    b = BRIEF.model_copy(update={"names_en": {A: "Qin PLUS EV", B: "Car B"}})
    facts = POL + [F(kind="lineup", attribute="低配", value="22.60万元", label_en="EV Base")]
    assert "| Qin PLUS EV Base |" in build_comparison(b, facts + computed_facts(b, facts)).price_tables
