"""行业内容全部来自 brief。用泰国彩妆的 brief 验证系统里没有残留汽车内容，也验证核对规则不会被 brief 改掉。不联网。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from src.briefing_flow.checks import check_briefing, check_fact, check_metric, weak_support
from src.briefing_flow.compare import build_comparison, computed_facts, insert_tables, metric_instructions
from src.briefing_flow.flow import read_prompt, render_prompt
from src.briefing_flow.models import BriefingBrief, Fact
from tests.car import CAR

ROOT = Path(__file__).resolve().parents[1]
BEAUTY = BriefingBrief.load(ROOT / "briefs/v2/flowerknows_thailand.json")
PROMPTS = ["planner", "researcher", "lineup", "synthesizer"]
CAR_WORDS = ["汽车", "车型", "大众", "续航", "指导价", "购置税", "vehicle", "Volkswagen", "car ", "RMB"]


def F(entity, attribute="a", value="v", **kw):
    return Fact(entity=entity, attribute=attribute, value=value, quote=kw.pop("quote", value), source_url="https://x.co.th/a/1", **kw)


def test_beauty_prompts_have_no_car_content():
    text = "\n".join(render_prompt(p, BEAUTY) for p in PROMPTS)
    text += "\n".join(metric_instructions(BEAUTY, d.need_metrics) for d in BEAUTY.dimensions if d.need_metrics)
    assert [w for w in CAR_WORDS if w in text] == []
    assert "泰国彩妆市场" in text and "## Regulation" in text and "{{" not in text


def test_templates_themselves_name_no_industry():
    text = "\n".join(read_prompt(p) for p in PROMPTS)
    assert [w for w in CAR_WORDS if w in text] == []


@pytest.mark.parametrize("brief", [CAR, BEAUTY])
def test_verification_rules_survive_any_brief(brief):
    r, s = render_prompt("researcher", brief), render_prompt("synthesizer", brief)
    for rule in ["逐字复制", "value 里的每个数字都必须在这条自己的 quote 里出现", "查不到就写进 gaps", "搜索结果的标题不能当证据"]:
        assert rule in r
    for rule in ["must cite the fact", "Do not fill gaps from memory", "Does not hold if", "There is no target number"]:
        assert rule in s


def _beauty_facts():
    t = BEAUTY.target
    return [
        F(t, "口红A 3g", "฿590", kind="lineup", label_en="Lipstick A 3g"), F(t, "眼影B 10g", "1,290 บาท", kind="lineup", label_en="Palette B 10g"),
        F("Mistine", "口红C 4g", "199 บาท", kind="lineup", label_en="Lipstick C 4g"),
        F(t, "口红A 3g", "490 บาท", metric="promo_price"), F(t, "口红A 3g", "3g", metric="volume"), F("Mistine", "口红C 4g", "3.5g", metric="volume"),
        F(t, "渠道", "Konvy 有售，第三方卖家", metric="channel", label_en="Konvy (third-party seller)"),
        F(t, "渠道", "Shopee", metric="channel"), F(t, "渠道2", "Shopee", metric="channel"),
    ]


def test_beauty_table_uses_its_own_rows_and_currency():
    facts = _beauty_facts()
    assert computed_facts(BEAUTY, facts) == []  # 没点名专用计算，就没有购车到手价
    c = build_comparison(BEAUTY, facts)
    t = c.price_tables
    assert "(prices in THB)" in t and "| Shelf price | 590 to 1290 [F1][F2] | 199 [F3] |" in t
    assert "| Promotional price | 490 [F4] | Not verified |" in t
    assert "| Net content | 3.0 g/ml [F5] | 3.5 g/ml [F6] |" in t
    assert "| Sales channels | Konvy (third-party seller) [F7]; Shopee [F8] | Not verified |" in t
    assert "| Thai FDA notification | Not verified |" in t and "| Brand | Versions |" in t
    assert not [w for w in ["trade-in", "Navigation", "CLTC", "RMB", "Vehicle"] if w in t]
    assert c.sales_table == "" and c.conflicts == []
    md = insert_tables("## Price and Products\nText.", c, BEAUTY)
    assert md.index("Core comparison") < md.index("Text.")


def test_beauty_briefing_goes_through_the_same_number_check():
    facts, tables = _beauty_facts(), build_comparison(BEAUTY, _beauty_facts()).text
    body = "\n".join(f"## {s}\n" for s in BEAUTY.required_sections)
    assert check_briefing(f"Lipstick A sells for THB 490 [F4].\n{body}", facts, BEAUTY.required_sections, tables).ok
    assert not check_briefing(f"Lipstick A sells for THB 390 [F4].\n{body}", facts, BEAUTY.required_sections, tables).ok


def test_metric_from_another_industry_is_rejected():
    assert "bad_metric" in {i.code for i in check_metric(F(BEAUTY.target, value="580km", metric="range_ev"), 0, BEAUTY)}


def _data(**kw):
    return {"case_id": "c", "target": "甲", "competitors": [], "dimensions": [{"key": "k", "name": "k"}], **kw}


@pytest.mark.parametrize("bad,msg", [
    ({"dimensions": [{"key": "k", "name": "k", "need_metrics": ["size"]}]}, "没定义"),
    ({"metrics": [{"name": "a", "label": "a", "how": "a", "versioned": True}]}, "need_lineup"),
    ({"metrics": [{"name": "a", "label": "a", "how": "a", "display": "range"}]}, "文字类"),
    ({"metrics": [{"name": "a", "label": "a", "how": "a"}] * 2}, "重名"),
    ({"metrics": [{"name": "a", "label": "a", "how": "a"}], "comparison_section": "没有的章节"}, "sections"),
    ({"calculator": "cn_nev_price_paid"}, "还需要"),
])
def test_broken_config_is_reported_before_any_money_is_spent(bad, msg):
    with pytest.raises(ValidationError, match=msg):
        BriefingBrief.model_validate(_data(**bad))


def test_minimal_brief_needs_no_industry_config():
    b = BriefingBrief.model_validate(_data())
    assert b.required_sections[0] == "Key Takeaways" and b.required_sections[-1] == "Recommendations"
    assert build_comparison(b, [F("甲")]).text == ""
    assert "{{" not in render_prompt("synthesizer", b)


def test_extends_lets_the_brief_override_the_profile(tmp_path):
    (tmp_path / "p.json").write_text(json.dumps({"industry": "X", "audience": "A"}), encoding="utf-8")
    (tmp_path / "b.json").write_text(json.dumps(_data(extends="p.json", audience="B")), encoding="utf-8")
    b = BriefingBrief.load(tmp_path / "b.json")
    assert (b.industry, b.audience) == ("X", "B")
    (tmp_path / "p.json").write_text(json.dumps({"extends": "b.json"}), encoding="utf-8")
    with pytest.raises(ValueError, match="循环"):
        BriefingBrief.load(tmp_path / "b.json")


THAI = "ลิปสติก Flower Knows รุ่นสตรอว์เบอร์รี ราคา 590 บาท สีสวยติดทนมาก"


def test_foreign_quote_is_not_flagged_only_for_its_script():
    """值是中文、摘录是泰语时，字面重合度必然接近0，不能据此说它没依据。"""
    assert weak_support(F(BEAUTY.target, value="消费者认为颜色好看、持久", quote=THAI)) is None
    assert weak_support(F(BEAUTY.target, value="有 SPF50 防晒", quote=THAI)) is not None  # 摘录里没有的术语照样提醒
    assert weak_support(F(BEAUTY.target, value="颜值高、空间大", quote="限时权益价分别为10.99万元、11.99万元")) is not None  # 同语言照旧


def test_foreign_page_title_warns_instead_of_blocking(tmp_path):
    from src.briefing_flow.mcp_server import cache_key, normalize_url
    for title, value, severity in [(THAI, "草莓系列口红售价590泰铢", "warn"), ("大众ID. AURA L5上市配置与市场反馈解读", "用户认为智能驾驶体验尚需提升", "severe")]:
        f = F(BEAUTY.target, value=value, quote=title)
        (tmp_path / f"{cache_key(f.source_url)}.txt").write_text(f"{f.source_url}\n{title}\n\n正文", encoding="utf-8")
        got = {i.code: i.severity for i in check_fact(f, 0, [BEAUTY.target], {normalize_url(f.source_url)}, tmp_path)}
        assert got.get("title_as_evidence") == severity
