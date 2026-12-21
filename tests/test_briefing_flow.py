"""v2 简报流程的离线测试：不调模型、不联网。

测的是“尺子”本身：质检会不会漏判、会不会误判，返工是不是只重跑没过的分支。
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

from src.briefing_flow import mcp_server
from src.briefing_flow.checks import check_briefing, check_table, load_fetched_urls, numbers_in
from src.briefing_flow.flow import BriefingFlow, PlanScopeError, RunPaths, validate_plan
from src.briefing_flow.models import BriefingBrief, Fact, FactTable, PlannedDimension, ResearchPlan
from tests.car import REQUIRED_SECTIONS

REPO = Path(__file__).resolve().parents[1]
BRIEF_PATH = REPO / "briefs" / "v2" / "aura_l5_vs_qin_plus_ev.json"

PAGE_HTML = """<html><head><title>大众ID. AURA L5上市</title><script>var x=1;</script></head><body>
<p>12月17日，一汽-大众ID. AURA L5正式上市，共推出3款配置，售价区间为11.49-13.99万元，权益后10.99-12.99万。</p>
<p>全系CLTC续航580km，Max版配备192线激光雷达和征程6H芯片，算力420TOPS。</p>
""" + "<p>填充正文，保证页面不会被当成反爬空页面。</p>" * 20 + "</body></html>"
URL = "https://www.example-auto.cn/news/2026/aura-l5.html"
QUOTE = "共推出3款配置，售价区间为11.49-13.99万元，权益后10.99-12.99万。"


class _Resp:
    def __init__(self, text: str, status: int = 200):
        self.text, self.status_code = text, status


@pytest.fixture()
def run_env(tmp_path, monkeypatch):
    monkeypatch.setenv("BRIEFING_AUDIT_LOG", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("BRIEFING_PAGE_CACHE", str(tmp_path / "pages"))
    monkeypatch.setenv("BRIEFING_BRANCH", "price_spec")
    monkeypatch.setattr(mcp_server.httpx, "get", lambda url, **kw: _Resp(PAGE_HTML))
    return tmp_path


def _fact(**kw) -> Fact:
    base = dict(entity="一汽-大众ID. AURA L5", attribute="限时权益价", value="10.99-12.99万元",
                source_url=URL, quote=QUOTE, source_type="media")
    base.update(kw)
    return Fact(**base)


# ---------------------------------------------------------------- MCP 工具


def test_fetch_page_writes_audit_and_cache(run_env):
    out = mcp_server.fetch_page(URL)
    assert "11.49-13.99万元" in out and "var x" not in out
    recs = [json.loads(l) for l in (run_env / "audit.jsonl").read_text().splitlines()]
    assert recs[-1]["tool"] == "fetch_page" and recs[-1]["ok"] and recs[-1]["branch"] == "price_spec"
    assert load_fetched_urls(run_env / "audit.jsonl", branch="price_spec") == {mcp_server.normalize_url(URL)}
    assert load_fetched_urls(run_env / "audit.jsonl", branch="policy") == set()


def test_fetch_page_rejects_http_error_and_empty_page(run_env, monkeypatch):
    monkeypatch.setattr(mcp_server.httpx, "get", lambda url, **kw: _Resp("not found", 404))
    assert mcp_server.fetch_page(URL).startswith("ERROR")
    monkeypatch.setattr(mcp_server.httpx, "get", lambda url, **kw: _Resp("<html><body>请开启JS</body></html>"))
    assert mcp_server.fetch_page(URL).startswith("ERROR")
    assert load_fetched_urls(run_env / "audit.jsonl") == set()


def test_find_in_page_requires_fetch_first(run_env):
    assert mcp_server.find_in_page(URL, "激光雷达").startswith("ERROR")
    mcp_server.fetch_page(URL)
    assert "192线激光雷达" in mcp_server.find_in_page(URL, "激光雷达")


def test_normalize_url():
    assert mcp_server.normalize_url("HTTPS://WWW.A.com/x/#top") == "https://www.a.com/x"


def test_mcp_server_exposes_tools_over_stdio():
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def list_tools():
        params = StdioServerParameters(command=sys.executable, args=["-m", "src.briefing_flow.mcp_server"], cwd=str(REPO))
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                return sorted(t.name for t in (await s.list_tools()).tools)

    assert asyncio.run(list_tools()) == ["fetch_page", "find_in_page", "search_and_open", "web_search"]


def _fake_serper(monkeypatch, links):
    monkeypatch.setenv("SEARCH_PROVIDER", "serper")
    monkeypatch.setenv("SERPER_API_KEY", "test")

    class R:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"organic": [{"title": f"标题{i}", "link": u, "snippet": "摘要里的假数字8.88万"} for i, u in enumerate(links)]}

    monkeypatch.setattr(mcp_server.httpx, "post", lambda *a, **kw: R())


def test_web_search_hides_snippets_and_drops_google_redirects(run_env, monkeypatch):
    _fake_serper(monkeypatch, ["https://www.google.com/goto?url=abc", URL])
    out = mcp_server.web_search("AURA L5 价格")
    assert URL in out and "google.com" not in out and "8.88" not in out


def test_search_and_open_really_fetches_and_returns_verbatim_lines(run_env, monkeypatch):
    _fake_serper(monkeypatch, [URL])
    out = mcp_server.search_and_open("AURA L5 价格", "售价 万元")
    assert QUOTE in out and "8.88" not in out and "填充正文" not in out
    assert load_fetched_urls(run_env / "audit.jsonl", branch="price_spec") == {mcp_server.normalize_url(URL)}


def test_search_and_open_failed_page_is_not_citable(run_env, monkeypatch):
    _fake_serper(monkeypatch, [URL])
    monkeypatch.setattr(mcp_server.httpx, "get", lambda url, **kw: _Resp(PAGE_HTML, 404))
    assert QUOTE not in mcp_server.search_and_open("AURA L5 价格", "售价")
    assert load_fetched_urls(run_env / "audit.jsonl") == set()


def test_blocked_host_is_not_hit_again(run_env, monkeypatch):
    calls = []
    monkeypatch.setattr(mcp_server.httpx, "get", lambda url, **kw: calls.append(url) or _Resp("denied", 567))
    assert mcp_server.fetch_page(URL).startswith("ERROR")
    assert mcp_server.fetch_page(URL + "?p=2").startswith("ERROR")
    assert len(calls) == 1 and load_fetched_urls(run_env / "audit.jsonl") == set()


def test_tools_accept_null_for_optional_args(run_env, monkeypatch):
    _fake_serper(monkeypatch, [URL])
    assert QUOTE in mcp_server.search_and_open("q", "售价", site=None, pages=None)
    assert URL in mcp_server.web_search("q", site=None, num=None)
    assert "192线" in mcp_server.find_in_page(URL, "激光雷达", window=None)
    assert QUOTE in mcp_server.fetch_page(URL, max_chars=None)


# ---------------------------------------------------------------- CrewAI 衔接


def test_mcp_tool_names_are_what_the_prompt_says():
    from crewai import Agent
    from crewai.mcp import MCPServerStdio

    from src.briefing_flow.crewai_glue import restore_tool_names
    from src.briefing_flow.flow import read_prompt

    import os
    server = MCPServerStdio(command=sys.executable, args=["-m", "src.briefing_flow.mcp_server"],
                            env={**os.environ, "PYTHONPATH": str(REPO)})
    agent = Agent(role="r", goal="g", backstory="b", llm="gpt-4o-mini")
    names = {t.name for t in restore_tool_names(agent.get_mcp_tools([server]))}
    assert names == {"fetch_page", "find_in_page", "search_and_open", "web_search"}
    assert all(n in read_prompt("researcher") for n in names - {"web_search"})


def test_responses_llm_round_trips_tool_calls():
    from types import SimpleNamespace as NS

    from crewai.utilities.agent_utils import extract_tool_call_info, is_tool_call_list

    from src.briefing_flow.crewai_glue import ResponsesLLM

    llm = ResponsesLLM(model="gpt-6.1-terra", api="responses", api_key="test")
    resp = NS(output=[NS(type="reasoning"), NS(type="function_call", call_id="c1", name="fetch_page", arguments='{"url": "u"}')])
    calls = llm._extract_function_calls_from_response(resp)
    assert is_tool_call_list(calls)
    assert extract_tool_call_info(calls[0]) == ("c1", "fetch_page", '{"url": "u"}')

    params = llm._prepare_responses_params([
        {"role": "system", "content": "s"}, {"role": "user", "content": "q"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", **{"function": calls[0]["function"]}}]},
        {"role": "tool", "tool_call_id": "c1", "name": "fetch_page", "content": "正文"},
    ])
    assert params["instructions"] == "s"
    assert params["input"] == [
        {"role": "user", "content": "q"},
        {"type": "function_call", "call_id": "c1", "name": "fetch_page", "arguments": '{"url": "u"}'},
        {"type": "function_call_output", "call_id": "c1", "output": "正文"},
    ]


# ---------------------------------------------------------------- 事实表质检

ENTS = ["一汽-大众ID. AURA L5", "比亚迪第三代秦PLUS EV"]


def _check(run_env, facts, gaps=()):
    fetched = load_fetched_urls(run_env / "audit.jsonl")
    return check_table(FactTable(dimension="price_spec", facts=facts, gaps=list(gaps)), ENTS, fetched, run_env / "pages")


def test_good_fact_passes(run_env):
    mcp_server.fetch_page(URL)
    res = _check(run_env, [_fact()], gaps=["比亚迪第三代秦PLUS EV：未找到价格页"])
    assert res.ok, res.issues


def test_not_fetched_is_severe(run_env):
    res = _check(run_env, [_fact()], gaps=["比亚迪第三代秦PLUS EV"])
    assert {i.code for i in res.issues} >= {"not_fetched"} and not res.ok


def test_paraphrased_quote_is_caught(run_env):
    mcp_server.fetch_page(URL)
    res = _check(run_env, [_fact(quote="大众ID. AURA L5售价11.49万起，权益价10.99万起，很有诚意")],
                 gaps=["比亚迪第三代秦PLUS EV"])
    assert "quote_not_found" in {i.code for i in res.issues}


def test_quote_whitespace_and_punctuation_tolerated(run_env):
    mcp_server.fetch_page(URL)
    res = _check(run_env, [_fact(quote="共推出3款配置, 售价区间为 11.49-13.99万元，权益后10.99-12.99万。")],
                 gaps=["比亚迪第三代秦PLUS EV"])
    assert res.ok, res.issues


@pytest.mark.parametrize("quote", [
    f"“{QUOTE}”",  # 模型给摘录外面包了一对引号
    f'"{QUOTE}"',
    f"「{QUOTE}」",
    "共推出3款配置，售价区间为11.49-13.99万元。",  # 在逗号处截断，自己补了句号
    "“共推出3款配置，售价区间为11.49-13.99万元。”",
])
def test_quote_wrapping_marks_are_not_part_of_quote(run_env, quote):
    """2026-12-21 首跑：37条 quote_not_found 里20条是这两种情况，引号里的字和原文完全一致。"""
    mcp_server.fetch_page(URL)
    res = _check(run_env, [_fact(quote=quote, value="11.49-13.99万元")], gaps=["比亚迪第三代秦PLUS EV"])
    assert res.ok, res.issues


@pytest.mark.parametrize("quote", [
    "“共推出3款配置，售价区间为11.49-14.99万元，权益后10.99-12.99万。”",  # 改了一个数字
    "“共推出3款配置……权益后10.99-12.99万。”",  # 用省略号跳过中间
    "“共推出3款配置，权益后10.99-12.99万。”",  # 悄悄删掉中间
    "“全系CLTC续航580km，共推出3款配置，售价区间为11.49-13.99万元”",  # 两句拼接
    "共推出“3款配置”，售价区间为11.49-13.99万元",  # 引号加在中间
])
def test_quote_unwrapping_does_not_loosen_the_check(run_env, quote):
    mcp_server.fetch_page(URL)
    res = _check(run_env, [_fact(quote=quote, value="3款")], gaps=["比亚迪第三代秦PLUS EV"])
    assert "quote_not_found" in {i.code for i in res.issues}


def test_quote_of_only_marks_is_too_short(run_env):
    mcp_server.fetch_page(URL)
    res = _check(run_env, [_fact(quote="“““3款配置”””。", value="3款")], gaps=["比亚迪第三代秦PLUS EV"])
    assert "quote_too_short" in {i.code for i in res.issues}


def test_number_not_in_quote(run_env):
    mcp_server.fetch_page(URL)
    res = _check(run_env, [_fact(value="9.99万元")], gaps=["比亚迪第三代秦PLUS EV"])
    assert "value_not_in_quote" in {i.code for i in res.issues}


def test_out_of_scope_entity_and_fake_domain(run_env):
    res = _check(run_env, [_fact(entity="特斯拉Model 3", source_url="https://example.com/a/b")],
                 gaps=ENTS)
    codes = {i.code for i in res.issues}
    assert {"entity_out_of_scope", "fake_domain"} <= codes


def test_uncovered_entity_without_gap(run_env):
    mcp_server.fetch_page(URL)
    res = _check(run_env, [_fact()])
    assert any(i.code == "uncovered_entity" and "秦PLUS" in i.message for i in res.issues)


def test_numbers_in_normalizes():
    assert numbers_in("售价10.990万，续航 1,050 km，算力420TOPS") == {"10.99", "1050", "420"}


# ---------------------------------------------------------------- 简报终检

FACTS = [
    _fact(),
    _fact(entity="比亚迪第三代秦PLUS EV", value="9.69-10.69万元", quote="限时优享价9.69-10.69万元"),
]


def _md(body: str) -> str:
    """正文放在最前面，不落进最后的 Recommendations 章节。建议部分在 test_compare.py 里单独测。"""
    return body + "\n\n" + "\n".join(f"## {s}\n" for s in REQUIRED_SECTIONS) + "Evidence is insufficient for a recommendation."


def test_briefing_traced_numbers_pass():
    md = _md("The L5 sells for RMB 10.99-12.99 (10k) after incentives [F1]. Qin PLUS EV: 9.69-10.69 [F2].")
    res = check_briefing(md, FACTS, REQUIRED_SECTIONS)
    assert res.ok, res.issues
    assert res.n_traced == res.n_numbers == 4


def test_briefing_wan_converted_to_units():
    md = _md("Entry price is RMB 109,900 [F1].")
    assert check_briefing(md, FACTS, REQUIRED_SECTIONS).ok


def test_briefing_uncited_and_untraceable_numbers():
    md = _md("The L5 has 600 km range.\nQin is RMB 8.99 (10k) [F2].")
    codes = {i.code for i in check_briefing(md, FACTS, REQUIRED_SECTIONS).issues}
    assert {"uncited_number", "number_not_in_fact"} <= codes


def test_briefing_explicit_calculation_checked():
    ok = _md("Entry gap: 10.99 - 9.69 = 1.30 (RMB 10k) [F1][F2].")
    bad = _md("Entry gap: 10.99 - 9.69 = 1.80 (RMB 10k) [F1][F2].")
    assert check_briefing(ok, FACTS, REQUIRED_SECTIONS).ok
    assert "bad_calculation" in {i.code for i in check_briefing(bad, FACTS, REQUIRED_SECTIONS).issues}


def test_briefing_missing_section_and_bad_ref():
    res = check_briefing("## Key Takeaways\nPrice 10.99 [F9].", FACTS, REQUIRED_SECTIONS)
    codes = {i.code for i in res.issues}
    assert {"missing_section", "unknown_fact_ref"} <= codes


# ---------------------------------------------------------------- 规划校验与整条 Flow


def _brief() -> BriefingBrief:
    """真实 brief，关掉在售版本清单的要求：这里测的是返工和续跑，清单在 test_lineup.py 里单独测。"""
    b = BriefingBrief.load(BRIEF_PATH)
    for d in b.dimensions:
        d.need_lineup, d.need_metrics = False, []
    b.dimensions = b.dimensions[:4]  # 销量维度是后加的，这些测试只看原来4个
    return b


def test_validate_plan_drops_out_of_scope_entities():
    b = _brief()
    plan = ResearchPlan(dimensions=[PlannedDimension(key=d.key, questions=["q"], entities=[b.target, "特斯拉Model Y"])
                                    for d in b.dimensions])
    cleaned = validate_plan(b, plan)
    assert all(d.entities == [b.target] for d in cleaned.dimensions)


def test_validate_plan_missing_dimension_raises():
    b = _brief()
    with pytest.raises(PlanScopeError):
        validate_plan(b, ResearchPlan(dimensions=[]))


def test_flow_retries_only_failing_branch_and_drops_bad_facts(tmp_path, monkeypatch):
    """price_spec 第一次交了一条没打开过的链接，返工后通过；其他分支一次通过、不重跑。
    终稿第一版有一个没引用的数字，重写一次后通过。"""
    b = _brief()
    paths = RunPaths(tmp_path / "run")
    monkeypatch.setenv("BRIEFING_PAGE_CACHE", str(paths.pages))
    monkeypatch.setenv("BRIEFING_AUDIT_LOG", str(paths.audit))
    monkeypatch.setattr(mcp_server.httpx, "get", lambda url, **kw: _Resp(PAGE_HTML))
    calls: dict[str, int] = {}

    def planner(brief):
        return ResearchPlan(dimensions=[PlannedDimension(key=d.key, questions=d.questions, entities=[brief.target])
                                        for d in brief.dimensions])

    def researcher(brief, dim, planned, feedback):
        calls[dim.key] = calls.get(dim.key, 0) + 1
        monkeypatch.setenv("BRIEFING_BRANCH", dim.key)  # 测试里串行，模拟各分支自己的 MCP 进程
        mcp_server.fetch_page(URL)
        facts = [_fact()]
        if dim.key == "price_spec" and not feedback:
            facts.append(_fact(source_url="https://www.example-auto.cn/never-opened/1"))
        return FactTable(dimension=dim.key, facts=facts)

    drafts = iter([
        _md("Price is 10.99 [F1]. Range is 600 km."),
        _md("Price is 10.99 [F1]."),
    ])

    def synthesizer(brief, facts, gaps, feedback):
        return next(drafts)

    flow = BriefingFlow(b, paths.root, planner=planner, researcher=researcher, synthesizer=synthesizer,
                        settings={"max_branch_retries": 2, "max_briefing_rewrites": 1, "max_parallel": 1})
    summary = flow.kickoff()

    assert calls == {"price_spec": 2, "tech_roadmap": 1, "policy": 1, "sentiment": 1}
    assert summary["branches"]["price_spec"]["attempts"][0]["n_severe"] == 1
    assert all(br["final_ok"] for br in summary["branches"].values())
    assert summary["verified_facts"] == 4
    assert summary["briefing_rewrites"] == 1 and summary["briefing_ok"]
    assert (paths.root / "briefing.md").read_text().startswith("Price is 10.99 [F1].")
    assert json.loads((paths.root / "run_summary.json").read_text())["architecture"] == "v2-flow"


def test_rework_keeps_passed_facts_and_shows_failed_content(run_env):
    """2026-12-21 首跑：price_spec 第2轮3条通过，第3轮新 agent 交了另一张表，最后归零。
    通过的事实要跨轮保留；返工意见要带上作废事实的原内容，新 agent 才知道改什么。"""
    from src.briefing_flow.flow import run_branch

    b = _brief()
    dim = b.dimensions[0]
    planned = PlannedDimension(key=dim.key, questions=["q"], entities=ENTS)
    seen: list[str] = []
    bad = _fact(attribute="续航", value="999km", quote="CLTC续航999km，这句原文里没有")

    def researcher(brief, d, p, feedback):
        seen.append(feedback)
        mcp_server.fetch_page(URL)
        if len(seen) == 1:
            return FactTable(dimension=d.key, facts=[_fact(), bad], gaps=[ENTS[1]])
        if len(seen) == 2:
            raise RuntimeError("connection reset")
        return FactTable(dimension=d.key, facts=[_fact(), _fact(attribute="续航", value="580km", quote="全系CLTC续航580km，Max版配备192线激光雷达")],
                         gaps=[ENTS[1]])

    paths = RunPaths(run_env)
    res = run_branch(b, dim, planned, researcher, paths, max_retries=2)
    assert "999km" in seen[1] and "10.99-12.99万元" in seen[1] and mcp_server.normalize_url(URL) in seen[1]
    assert "999km" in seen[2] and "connection reset" in seen[2]  # 报错那轮不丢问题清单
    assert res.check.ok and [f.value for f in res.table.facts] == ["10.99-12.99万元", "580km"]  # 重交的旧事实不重复计数
    assert res.attempts[2]["n_kept"] == 1


def test_kept_facts_survive_when_later_round_is_worse(run_env):
    from src.briefing_flow.flow import run_branch

    b = _brief()
    dim = b.dimensions[0]
    planned = PlannedDimension(key=dim.key, questions=["q"], entities=ENTS)
    calls = []

    def researcher(brief, d, p, feedback):
        calls.append(1)
        mcp_server.fetch_page(URL)
        if len(calls) == 1:
            return FactTable(dimension=d.key, facts=[_fact()])
        return FactTable(dimension=d.key, facts=[_fact(attribute="x", source_url="https://www.example-auto.cn/never/1")])

    res = run_branch(b, dim, planned, researcher, RunPaths(run_env), max_retries=1)
    assert not res.check.ok  # 没覆盖秦PLUS，还是不合格，标准没变
    assert len(res.check.passed_facts) == 1 and len(res.check.failed_facts) == 1


def test_all_branches_crashing_is_not_reported_as_ok(tmp_path):
    """2026-12-21 tiered 首跑：4个研究员全部因接口报错没跑起来，0条事实，run_summary 却写着 ok。"""
    b = _brief()

    def planner(brief):
        return ResearchPlan(dimensions=[PlannedDimension(key=d.key, questions=["q"], entities=brief.entities) for d in brief.dimensions])

    def researcher(brief, dim, planned, feedback):
        raise RuntimeError("400 Bad Request")

    flow = BriefingFlow(b, tmp_path / "run", planner=planner, researcher=researcher,
                        synthesizer=lambda *a: _md("Nothing is known."),
                        settings={"max_branch_retries": 1, "max_briefing_rewrites": 0, "max_parallel": 2})
    summary = flow.kickoff()
    assert not any(br["final_ok"] for br in summary["branches"].values())
    assert not summary["briefing_ok"]
    assert "failed to run" in summary["gaps"]["policy"][0]


def test_parse_fact_table_keeps_quote_byte_for_byte():
    from src.briefing_flow.flow import parse_fact_table

    raw = "```json\n" + json.dumps({"dimension": "写错的维度", "facts": [_fact().model_dump()], "gaps": ["g"]}, ensure_ascii=False) + "\n```"
    table = parse_fact_table(raw, "price_spec")
    assert table.dimension == "price_spec" and table.facts == [_fact()] and table.gaps == ["g"]
    for bad in ["查不到任何内容", '{"facts": [{"entity": "只有车型"}]}', '{"facts": [}']:
        with pytest.raises(ValueError):
            parse_fact_table(bad, "price_spec")


# ---------------------------------------------------------------- 简报终检：2026-12-21 实跑里的误判和漏判


@pytest.mark.parametrize("body", [
    "Entry price gap: 10.99 - 9.69 = 1.30万元. [F1][F2] The Qin is cheaper.",  # 引用放在句号后面
    "It starts at 10.99 for the ID. AURA L5 [F1].",  # “ID.”里的点不是句号
    "1. Watch the Qin.\n2. Review trims.",  # 列表序号
])
def test_briefing_sentence_split_false_positives(body):
    res = check_briefing(_md(body), FACTS, REQUIRED_SECTIONS)
    assert res.ok, res.issues


def test_citation_after_period_does_not_cover_next_sentence():
    """引用归前一句以后，后一句有数字就必须有自己的引用，不能蹭前一句的。"""
    res = check_briefing(_md("The L5 is new. [F1] It starts at 10.99."), FACTS, REQUIRED_SECTIONS)
    assert "uncited_number" in {i.code for i in res.issues}


def test_list_item_content_is_still_checked():
    res = check_briefing(_md("1. Cut the price to 8.88 now."), FACTS, REQUIRED_SECTIONS)
    assert "uncited_number" in {i.code for i in res.issues}


def test_version_number_glued_to_letters():
    facts = [_fact(value="CEA1.4架构", quote="搭载CEA1.4版本电子电气架构，全车控制单元精简30%")]
    assert check_briefing(_md("It uses CEA 1.4 [F1]."), facts, REQUIRED_SECTIONS).ok
    assert not check_briefing(_md("It uses CEA 1.5 [F1]."), facts, REQUIRED_SECTIONS).ok
    # 型号里的整数仍然不算数字来源
    model = [_fact(value="L5", quote="一汽-大众ID. AURA L5正式上市")]
    assert not check_briefing(_md("It has 5 trims [F1]."), model, REQUIRED_SECTIONS).ok


def test_wan_written_as_thousand_is_caught():
    """4o-mini 把 11.49万 写成 11.49 thousand，数字对得上但价格差了10倍，旧规则放过了。"""
    for bad in ["RMB 10.99 thousand", "RMB 10.99k", "RMB 12.99 million"]:
        codes = {i.code for i in check_briefing(_md(f"It costs {bad} [F1]."), FACTS, REQUIRED_SECTIONS).issues}
        assert "wrong_unit" in codes, bad
    for good in ["RMB 10.99 (10k)", "RMB 10.99万", "RMB 109.9 thousand"]:
        codes = {i.code for i in check_briefing(_md(f"It costs {good} [F1]."), FACTS, REQUIRED_SECTIONS).issues}
        assert "wrong_unit" not in codes, good
