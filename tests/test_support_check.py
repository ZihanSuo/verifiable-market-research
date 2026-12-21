"""“摘录撑不撑得起结论”的检查。用例都来自 2026-12-21 的17次运行，不联网、不调模型。"""

from __future__ import annotations

import pytest

from src.briefing_flow import mcp_server
from src.briefing_flow.checks import check_briefing, check_table, is_empty_value, load_fetched_urls, weak_support
from src.briefing_flow.flow import REQUIRED_SECTIONS
from src.briefing_flow.models import FactTable
from tests.test_briefing_flow import URL, _fact, _md, _Resp

TITLE = "大众ID. AURA L5上市：智能掀背超级家轿配置与市场反馈解读"
ENT = "一汽-大众ID. AURA L5"


@pytest.fixture()
def codes(tmp_path, monkeypatch):
    monkeypatch.setenv("BRIEFING_AUDIT_LOG", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("BRIEFING_PAGE_CACHE", str(tmp_path / "pages"))

    def run(title=TITLE, body="", **fact):
        html = f"<html><head><title>{title}</title></head><body><h1>{title}</h1><p>{body}</p>{'<p>填充正文。</p>' * 60}</body></html>"
        monkeypatch.setattr(mcp_server.httpx, "get", lambda url, **kw: _Resp(html))
        mcp_server.fetch_page(URL)
        res = check_table(FactTable(dimension="d", facts=[_fact(**fact)], gaps=[ENT]), [ENT],
                          load_fetched_urls(tmp_path / "audit.jsonl"), tmp_path / "pages")
        return {i.code: i.severity for i in res.issues}
    return run


@pytest.mark.parametrize("value", ["", "N/A", "不明", "无", "暂无相关信息。", "未找到该车型的电子电气架构具体信息。"])
def test_placeholder_value_is_rejected(value):
    assert is_empty_value(value)


@pytest.mark.parametrize("value", [
    "无图漫游泊车和AES自动紧急转向标注为后续OTA释放，不计为上市即交付功能。",
    "无激光雷达", "上市当日尚无四驱版本在售", "没有第二代刀片电池", "10.99万元",
])
def test_real_value_starting_with_negation_is_kept(value):
    assert not is_empty_value(value)


def test_empty_value_is_severe(codes):
    body = "电池本身则全系采用宁德时代磷酸铁锂、CLTC续航580公里。"
    assert codes(body=body, value="N/A", quote=body).get("empty_value") == "severe"


def test_title_that_does_not_say_it_is_severe(codes):
    got = codes(value="用户反馈认为智能驾驶的体验尚需提升，尤其在软件迭代和实际使用中需要验证。", quote=TITLE + "。")
    assert got.get("title_as_evidence") == "severe"


def test_title_that_states_the_fact_is_fine(codes):
    t = "一汽-大众ID. AURA L5纯电轿车上市，限时权益价10.99万元起"
    assert "title_as_evidence" not in codes(title=t + " - 新浪汽车", value="限时权益价10.99万元起", quote=t)


def test_body_sentence_is_never_title_evidence(codes):
    body = "整体属于那种喜欢的人特别喜欢、get不到的人就觉得奇怪的设计。"
    assert "title_as_evidence" not in codes(body=body, value="车主认为造型有审美分歧", quote=body)


@pytest.mark.parametrize("value,quote", [
    ("仅Pro领航版和Max版提供城市NOA。", "把价格、续航、安全、空间和版本放在一起看，结论会比一句“便宜不便宜”更可靠。"),
    ("车载计算平台支持高性能算法，具备开放的OTA能力。", "MT8676高性能座舱芯片"),
    ("颜值高、空间大", "限时权益价分别为10.99万元、11.99万元和12.99万元。"),
])
def test_weak_support_is_flagged(value, quote):
    assert weak_support(_fact(value=value, quote=quote))


@pytest.mark.parametrize("value,quote", [
    ("轴距2800mm", "轴距为2800毫米"),  # 单位换写法不算新术语
    ("580 Max激光雷达版搭载地平线征程6H芯片", "580 MAX激光雷达版配备192线激光雷达，搭载地平线征程6H芯片"),
    ("AURA L5采用CEA 1.4架构", "搭载CEA1.4版本电子电气架构"),
])
def test_well_supported_is_not_flagged(value, quote):
    assert weak_support(_fact(value=value, quote=quote)) is None


def test_weak_support_warns_but_does_not_block(codes):
    """人工看过，字面不重合的事实里有不少是正常概括，所以只提醒，不作废。"""
    body = "但凡是一个正常身高的人，都说坐垫很短，尤其是后座"
    got = codes(body=body, value="有论坛回复者质疑舒适性不足", quote=body)
    assert got == {"weak_support": "warn"}


def test_briefing_lists_cited_weak_facts_without_failing():
    facts = [_fact(), _fact(value="颜值高、空间大", quote="限时权益价分别为10.99万元、11.99万元和12.99万元。")]
    res = check_briefing(_md("Price is 10.99 [F1]. Users like the design [F2]."), facts, REQUIRED_SECTIONS)
    assert res.ok and res.weak_refs == [2]
    assert res.to_dict()["weak_refs"] == [2]
    assert check_briefing(_md("Price is 10.99 [F1]."), facts, REQUIRED_SECTIONS).weak_refs == []


HALF = dict(value="购置税减半征收，每辆减税不超过1.5万元。", quote="期间的新能源汽车减半征收车辆购置税，其中，每辆新能源乘用车减税额不超过1.5万元")


@pytest.mark.parametrize("text", ["a 50% purchase-tax reduction", "a 50 percent purchase-tax cut"])
def test_half_written_as_50_percent_is_traced(text):
    """两个案例各有一次终稿只因为这个数不合格：原文“减半征收”，简报写 50%。"""
    assert check_briefing(_md(f"NEVs receive {text} [F1]."), [_fact(**HALF)], REQUIRED_SECTIONS).ok


@pytest.mark.parametrize("text,fact", [
    ("a 50% tax cut", {}),  # 引用的事实里没有“减半”
    ("a 50 kWh battery", HALF),  # 50不是百分比
    ("a 60% tax cut", HALF),
    ("a 50% tax cut", dict(value="一半车主满意", quote="调查显示，大约一半车主对续航表示满意")),  # 只认“减半”
])
def test_half_rule_is_narrow(text, fact):
    codes = {i.code for i in check_briefing(_md(f"It has {text} [F1]."), [_fact(**fact)], REQUIRED_SECTIONS).issues}
    assert "number_not_in_fact" in codes


def test_prompts_contain_no_real_prices():
    """硬规则2：提示词不能写死车型价格。成稿提示词的举例曾经用了第一个案例的真实价格。"""
    from src.briefing_flow.flow import read_prompt

    for real in ("12.99", "10.99", "10.69", "9.69", "11.49", "13.99"):
        assert real not in read_prompt("synthesizer") + read_prompt("researcher") + read_prompt("planner")
