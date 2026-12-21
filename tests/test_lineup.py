"""在售版本清单：2026-12-21 问界新M7 的简报漏了27.98万起的经典版，虽然两次运行都打开过写明它的网页。"""

from __future__ import annotations

import pytest

from src.briefing_flow import mcp_server
from src.briefing_flow.checks import check_briefing, check_table, load_fetched_urls
from src.briefing_flow.flow import RunPaths, run_branch
from src.briefing_flow.models import BriefingBrief, Dimension, Fact, FactTable, PlannedDimension
from tests.car import CAR, REQUIRED_SECTIONS
from tests.test_briefing_flow import BRIEF_PATH, PAGE_HTML, URL, _fact, _md, _Resp

A, B = "一汽-大众ID. AURA L5", "比亚迪第三代秦PLUS EV"
VER = dict(kind="lineup", attribute="入门版", value="指导价11.49万元", quote="共推出3款配置，售价区间为11.49-13.99万元")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    p = RunPaths(tmp_path)
    monkeypatch.setenv("BRIEFING_AUDIT_LOG", str(p.audit))
    monkeypatch.setenv("BRIEFING_PAGE_CACHE", str(p.pages))
    monkeypatch.setenv("BRIEFING_BRANCH", "price_spec")
    monkeypatch.setattr(mcp_server.httpx, "get", lambda url, **kw: _Resp(PAGE_HTML))
    mcp_server.fetch_page(URL)
    return p


def _codes(env, facts, gaps=(), need=True, ents=(A,)):
    t = FactTable(dimension="price_spec", facts=facts, gaps=list(gaps))
    return {i.code for i in check_table(t, list(ents), load_fetched_urls(env.audit), env.pages, CAR, Dimension(key="d", name="d", need_lineup=need)).issues}


def test_old_fact_files_still_load():
    assert Fact(entity=A, attribute="a", value="v", source_url=URL, quote="q").kind == "fact"


def test_missing_lineup_fails_only_when_required(env):
    assert "missing_lineup" in _codes(env, [_fact()])
    assert "missing_lineup" not in _codes(env, [_fact()], need=False)
    assert "missing_lineup" not in _codes(env, [_fact(**VER)])


def test_lineup_is_per_vehicle_and_must_pass_quote_check(env):
    assert "missing_lineup" in _codes(env, [_fact(**VER)], gaps=[B], ents=(A, B))
    assert "missing_lineup" not in _codes(env, [_fact(**VER)], gaps=[f"{B}：未找到在售版本清单"], ents=(A, B))
    assert "missing_lineup" in _codes(env, [_fact(**{**VER, "quote": "编造的摘录，售价11.49万元起"})])


def test_branch_reworks_until_lineup_is_there(env):
    brief = BriefingBrief.load(BRIEF_PATH)
    dim = brief.dimensions[0]
    dim.need_metrics = []  # 对比表指标在 test_compare.py 里测
    assert dim.need_lineup
    seen = []

    def researcher(b, d, p, feedback):
        seen.append(feedback)
        return FactTable(dimension=d.key, facts=[_fact()] if len(seen) == 1 else [_fact(**VER)])

    res = run_branch(brief, dim, PlannedDimension(key=dim.key, questions=["q"], entities=[A]), researcher, env, 2)
    assert res.ok and len(seen) == 2 and "missing_lineup" in seen[1]


LINEUP = [
    _fact(kind="lineup", attribute="老平台四驱版", value="7.77万元", quote="老平台四驱版指导价7.77万元"),
    _fact(kind="lineup", attribute="Max版", value="13.99万元", quote="Max版指导价13.99万元"),
    _fact(entity=B, value="7.77万元", quote="指导价7.77万元"),
]


def _omitted(body):
    return [i.message for i in check_briefing(_md(body), LINEUP, REQUIRED_SECTIONS).issues if i.code == "lineup_omitted"]


def test_briefing_must_mention_every_version():
    got = _omitted("The Max trim lists at RMB 13.99 (10k) [F2].")
    assert len(got) == 1 and "老平台四驱版" in got[0] and "[F1]" in got[0]
    assert _omitted("It lists at 7.77 [F1] and 13.99 [F2].") == []


def test_version_counts_when_named_in_data_gaps():
    assert _omitted("Max is 13.99 [F2].\n\nAn older-platform AWD version is also on sale and is not compared here [F1].") == []


def test_same_price_of_another_vehicle_does_not_count():
    assert len(_omitted("Max is 13.99 [F2]. The Qin lists at 7.77 [F3].")) == 1


def test_price_cited_through_another_fact_of_same_vehicle_counts():
    facts = [*LINEUP, _fact(value="7.77-13.99万元", quote="指导价7.77-13.99万元")]
    res = check_briefing(_md("The range is 7.77-13.99 [F4]."), facts, REQUIRED_SECTIONS)
    assert res.ok, res.issues
