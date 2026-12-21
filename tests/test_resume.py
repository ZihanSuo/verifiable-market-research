"""断点续跑的离线测试：不调模型、不联网。

2026-12-21 两次 strong 运行调研全部做完，成稿时 OpenAI 余额用完，已花的钱和事实都接不上。"""

from __future__ import annotations

import json
import shutil
from types import SimpleNamespace as NS

import pytest

from src.briefing_flow import mcp_server
from src.briefing_flow.flow import BriefingFlow, ResumeError, RunPaths, Usage, _kickoff, resume_status
from src.briefing_flow.models import FactTable, PlannedDimension, ResearchPlan
from tests.test_briefing_flow import PAGE_HTML, URL, _brief, _fact, _md, _Resp

SETTINGS = {"max_branch_retries": 2, "max_briefing_rewrites": 1, "max_parallel": 1}
MODELS = {"planner": "p", "researcher": "r", "synthesizer": "s"}
QUOTA = RuntimeError("Error code: 429 - {'error': {'code': 'credit_balance_exhausted', 'type': 'insufficient_quota'}}")
BAD = dict(attribute="续航", value="999km", quote="CLTC续航999km，这句原文里没有")


class Fakes:
    """假的规划、调研、成稿。calls 记录谁被调用过；fail 里的环节会抛余额不足。"""

    def __init__(self, paths, monkeypatch, fail=(), bad_in=(), drafts=("Price is 10.99 [F1].",)):
        self.paths, self.mp, self.fail, self.bad_in = paths, monkeypatch, fail, bad_in
        self.drafts, self.calls, self.feedback, self.usage = iter(drafts), [], {}, Usage()

    def planner(self, brief):
        self.calls.append("plan")
        self.usage.add("planner", {"total_tokens": 10})
        return ResearchPlan(dimensions=[PlannedDimension(key=d.key, questions=["q"], entities=[brief.target]) for d in brief.dimensions])

    def researcher(self, brief, dim, planned, feedback):
        self.calls.append(dim.key)
        self.feedback[dim.key] = feedback
        if dim.key in self.fail and (feedback or dim.key not in self.bad_in):
            raise QUOTA
        self.usage.add(f"researcher:{dim.key}", {"total_tokens": 100})
        self.mp.setenv("BRIEFING_BRANCH", dim.key)
        mcp_server.fetch_page(URL)
        return FactTable(dimension=dim.key, facts=[_fact()] + ([_fact(**BAD)] if dim.key in self.bad_in else []))

    def synthesizer(self, brief, facts, gaps, feedback):
        self.calls.append("synth")
        if "synth" in self.fail:
            raise QUOTA
        self.usage.add("synthesizer", {"total_tokens": 1})
        return _md(next(self.drafts))

    def run(self, resume=False, models=MODELS):
        flow = BriefingFlow(_brief(), self.paths.root, planner=self.planner, researcher=self.researcher,
                            synthesizer=self.synthesizer, settings=SETTINGS, models=models, usage=self.usage, resume=resume)
        return flow.kickoff()


@pytest.fixture()
def paths(tmp_path, monkeypatch):
    p = RunPaths(tmp_path / "run")
    monkeypatch.setenv("BRIEFING_PAGE_CACHE", str(p.pages))
    monkeypatch.setenv("BRIEFING_AUDIT_LOG", str(p.audit))
    monkeypatch.setattr(mcp_server.httpx, "get", lambda url, **kw: _Resp(PAGE_HTML))
    return p


def test_resume_after_synth_crash_only_writes_briefing(paths, monkeypatch):
    with pytest.raises(RuntimeError):
        Fakes(paths, monkeypatch, fail=["synth"]).run()
    before = paths.read_json("progress.json")
    assert before["usage"]["planner"]["total_tokens"] == 10  # 崩了，用量还在

    again = Fakes(paths, monkeypatch)
    s = again.run(resume=True)
    assert again.calls == ["synth"]
    assert s["briefing_ok"] and s["verified_facts"] == 4
    assert s["sessions"] == 2 and s["usage_complete"]
    assert sum(u["total_tokens"] for u in s["usage"].values()) == 10 + 4 * 100 + 1  # 两次运行合计
    assert s["seconds"] >= before["seconds"]


def test_quota_error_stops_without_burning_retries_then_resumes_that_branch(paths, monkeypatch):
    first = Fakes(paths, monkeypatch, fail=["policy"], bad_in=["policy"])
    with pytest.raises(RuntimeError):
        first.run()
    assert first.calls.count("policy") == 2 and "synth" not in first.calls  # 没有拿残缺的事实硬去成稿
    status = resume_status(_brief(), paths, SETTINGS)
    assert any("policy" in x and "还能返工2次" in x for x in status)

    again = Fakes(paths, monkeypatch)
    s = again.run(resume=True)
    assert again.calls == ["policy", "synth"]  # 只重跑没过的分支
    assert "999km" in again.feedback["policy"]  # 返工意见接得上
    assert [a["attempt"] for a in s["branches"]["policy"]["attempts"]] == [0, 1]
    assert s["branches"]["policy"]["attempts"][1]["n_kept"] == 1


def test_resume_reuses_rejected_draft_and_only_rewrites(paths, monkeypatch):
    first = Fakes(paths, monkeypatch, drafts=["Range is 600 km."])  # 第二稿取不到，抛 StopIteration
    with pytest.raises(BaseException):
        first.run()
    assert (paths.root / "briefing_try0.md").exists()
    again = Fakes(paths, monkeypatch)
    s = again.run(resume=True)
    assert again.calls == ["synth"] and s["briefing_rewrites"] == 1 and s["briefing_ok"]


def test_changed_facts_retire_old_drafts(paths, monkeypatch):
    """事实变了，F编号会错位，旧初稿不能复用，但也不能删。"""
    with pytest.raises(RuntimeError):
        Fakes(paths, monkeypatch, fail=["synth"]).run()
    (paths.root / "briefing_try0.md").write_text(_md("旧初稿 10.99 [F1]."), encoding="utf-8")
    facts = paths.read_json("verified_facts.json")
    paths.write_json("verified_facts.json", facts[1:])
    again = Fakes(paths, monkeypatch)
    assert again.run(resume=True)["briefing_ok"] and again.calls == ["synth"]
    assert "旧初稿" in (paths.root / "stale_briefing_try0.md").read_text(encoding="utf-8")


def test_resume_rechecks_facts_instead_of_trusting_old_result(paths, monkeypatch):
    with pytest.raises(RuntimeError):
        Fakes(paths, monkeypatch, fail=["synth"]).run()
    t = paths.read_json("facts_policy_try0.json")
    t["facts"][0]["quote"] = "被改过的摘录，网页原文里没有这一句"
    paths.write_json("facts_policy_try0.json", t)
    again = Fakes(paths, monkeypatch)
    again.run(resume=True)
    assert again.calls == ["policy", "synth"]


def test_resume_refuses_bad_states(paths, monkeypatch):
    with pytest.raises(ResumeError, match="不存在"):
        Fakes(paths, monkeypatch).run(resume=True)
    with pytest.raises(RuntimeError):
        Fakes(paths, monkeypatch, fail=["synth"]).run()
    with pytest.raises(ResumeError, match="模型"):
        Fakes(paths, monkeypatch).run(resume=True, models={**MODELS, "synthesizer": "other"})
    shutil.move(paths.pages, paths.root / "pages_moved")
    with pytest.raises(ResumeError, match="pages"):
        Fakes(paths, monkeypatch).run(resume=True)
    shutil.move(paths.root / "pages_moved", paths.pages)
    Fakes(paths, monkeypatch).run(resume=True)
    with pytest.raises(ResumeError, match="已经完成"):
        Fakes(paths, monkeypatch).run(resume=True)


def test_old_run_without_progress_is_marked_incomplete(paths, monkeypatch):
    with pytest.raises(RuntimeError):
        Fakes(paths, monkeypatch, fail=["synth"]).run()
    for p in [paths.root / "progress.json", *paths.root.glob("attempts_*.json")]:
        p.unlink()
    s = Fakes(paths, monkeypatch).run(resume=True)
    assert s["usage_complete"] is False and s["sessions"] == 2
    assert s["branches"]["policy"]["attempts"][0]["n_passed"] == 1


def test_usage_is_recorded_when_call_fails():
    def boom(msg):
        raise QUOTA

    usage = Usage()
    agent = NS(kickoff=boom, llm=NS(get_token_usage_summary=lambda: {"total_tokens": 7}))
    with pytest.raises(RuntimeError):
        _kickoff(agent, "synthesizer", usage, "m")
    assert usage.by_role == {"synthesizer": {"total_tokens": 7}}
