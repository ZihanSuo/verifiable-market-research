"""搜索服务切换、市场语言和额度用完的处理。不联网。"""

from __future__ import annotations

import json
import time

import pytest

from src.briefing_flow import mcp_server, search
from src.briefing_flow.flow import RunPaths, is_fatal, run_branch, search_quota_hit
from src.briefing_flow.models import BriefingBrief, Dimension, FactTable, PlannedDimension


class Resp:
    def __init__(self, status=200, data=None, text=""):
        self.status_code, self._d, self.text = status, data or {}, text

    def json(self):
        return self._d


@pytest.fixture()
def post(monkeypatch, tmp_path):
    sent = []
    for k in ("SEARCH_PROVIDER", "BRIEFING_COUNTRY", "BRIEFING_LANGUAGE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("SERPER_API_KEY", "s-key"); monkeypatch.setenv("TAVILY_API_KEY", "t-key")
    monkeypatch.setenv("BRIEFING_AUDIT_LOG", str(tmp_path / "audit.jsonl"))
    monkeypatch.setattr(search, "WAITS", (0, None))

    def install(*resps):
        it = iter(resps)
        monkeypatch.setattr(search.httpx, "post", lambda url, **kw: sent.append((url, kw)) or next(it))
        return sent
    return install


def test_default_is_serper_with_china(post):
    sent = post(Resp(data={"organic": [{"title": "t", "link": "https://a.cn/1"}]}))
    assert search.search("q", "gov.cn") == [{"title": "t", "link": "https://a.cn/1"}]
    assert "serper" in sent[0][0] and sent[0][1]["json"] == {"q": "q site:gov.cn", "num": 10, "gl": "cn", "hl": "zh-cn"}


@pytest.mark.parametrize("country,lang,name", [("cn", "zh-cn", "china"), ("th", "th", "thailand"), ("gb", "en", "united kingdom")])
def test_tavily_market_and_site(post, monkeypatch, country, lang, name):
    monkeypatch.setenv("SEARCH_PROVIDER", "tavily")
    monkeypatch.setenv("BRIEFING_COUNTRY", country); monkeypatch.setenv("BRIEFING_LANGUAGE", lang)
    sent = post(Resp(data={"results": [{"title": "t", "url": "https://a/1", "content": "摘要8.88万"}]}), Resp(data={"results": []}))
    assert search.search("q site:x.com") == [{"title": "t", "link": "https://a/1"}]  # 摘要不往外给
    body = sent[0][1]["json"]
    assert (body["country"], body["language"], body["query"], body["include_domains"]) == (name, lang, "q", ["x.com"])
    assert "filter_by_language" not in body
    monkeypatch.setenv("BRIEFING_ONLY_LANGUAGE", "1")
    search.search("q")
    assert "include_domains" not in sent[1][1]["json"] and sent[1][1]["json"]["filter_by_language"] is True


def test_config_is_checked_before_spending_money(post, monkeypatch):
    monkeypatch.setenv("SEARCH_PROVIDER", "bing")
    with pytest.raises(search.SearchError, match="bing"):
        search.check_config()
    monkeypatch.setenv("SEARCH_PROVIDER", "tavily"); monkeypatch.setenv("BRIEFING_COUNTRY", "xx")
    with pytest.raises(search.SearchError, match="xx"):
        search.check_config()
    monkeypatch.setenv("TAVILY_API_KEY", "")
    with pytest.raises(search.SearchError, match="TAVILY_API_KEY"):
        search.check_config()


def test_rate_limit_is_retried(post):
    sent = post(Resp(429), Resp(data={"organic": []}))
    assert search.search("q") == [] and len(sent) == 2


@pytest.mark.parametrize("name,resp", [("serper", Resp(400, text='{"message":"Not enough credits"}')), ("tavily", Resp(432)), ("tavily", Resp(433))])
def test_quota_is_reported_and_audited(post, monkeypatch, tmp_path, name, resp):
    monkeypatch.setenv("SEARCH_PROVIDER", name)
    post(resp)
    out = mcp_server.web_search("q")
    assert search.QUOTA in out and "key" not in out
    rec = json.loads((tmp_path / "audit.jsonl").read_text().splitlines()[-1])
    assert rec["provider"] == name and search.QUOTA in rec["error"]


def test_other_errors_are_not_quota(post):
    post(Resp(400, text="bad query"))
    assert search.QUOTA not in mcp_server.web_search("q")


def test_branch_stops_at_once_when_search_quota_runs_out(tmp_path):
    paths = RunPaths(tmp_path)
    calls = []

    def researcher(b, d, p, fb):
        calls.append(1)
        paths.audit.write_text(json.dumps({"ts": time.time(), "tool": "web_search", "ok": False, "error": search.QUOTA}) + "\n")
        return FactTable(dimension="k")

    brief = BriefingBrief(case_id="c", target="甲", launch_date="d", competitors=[], dimensions=[])
    with pytest.raises(RuntimeError) as e:
        run_branch(brief, Dimension(key="k", name="k"), PlannedDimension(key="k", questions=["q"], entities=["甲"]), researcher, paths, 2)
    assert is_fatal(e.value) and len(calls) == 1
    assert not search_quota_hit(paths.audit, time.time() + 1)  # 充值后续跑，旧的失败记录不再触发
