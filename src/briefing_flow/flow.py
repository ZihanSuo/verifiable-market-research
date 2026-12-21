"""v2：并行调研、串行综合、定点返工。

v1 的问题：任务一个接一个跑，后面的任务把前面所有输出都塞进上下文。
前面写错的数字会被后面直接沿用；价格、技术、政策这些互不依赖的部分也被迫排队。

v2 的五步：
1. plan        规划员把每个维度要查的问题列出来；车型范围由 brief 固定，代码校验不许越界
2. research    4个研究员并行，各自只看到自己的维度，交结构化事实表
3. （分支内）   每张事实表单独过代码质检，没过的分支带着问题清单返工，其他分支不重跑
4. synthesize  分析师只拿通过质检的事实写简报，没有搜索工具
5. final_check 代码核对简报里每个数字都能追溯到被引用的事实，没过就带问题重写一次

为了能离线测试，规划、调研、成稿三个调用模型的环节都可以注入替身（见 tests/test_briefing_flow.py）。
"""

from __future__ import annotations

import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import yaml
from crewai.flow.flow import Flow, listen, start
from pydantic import BaseModel, Field

from .checks import SEVERE, TableCheck, check_briefing, check_table, load_fetched_urls, verified_facts
from .models import BriefingBrief, Dimension, Fact, FactTable, PlannedDimension, ResearchPlan

PKG_DIR = Path(__file__).resolve().parent
REPO_ROOT = PKG_DIR.parents[1]
CONFIG_DIR = PKG_DIR / "config"
REQUIRED_SECTIONS = [
    "Key Takeaways",
    "Price and Specs",
    "Technology",
    "Policy Context",
    "Early Market Reaction",
    "Implications for Volkswagen",
    "Data Gaps",
]


# ---------------------------------------------------------------- 配置


def load_settings() -> dict:
    return yaml.safe_load((CONFIG_DIR / "models.yaml").read_text(encoding="utf-8"))


def resolve_models(profile: str | None = None) -> dict[str, str]:
    settings = load_settings()
    profile = profile or settings.get("default_profile", "tiered")
    models = dict(settings["profiles"][profile])
    for role in models:
        override = os.getenv(f"BRIEFING_MODEL_{role.upper()}")
        if override:
            models[role] = override
    return models


def read_prompt(name: str) -> str:
    return (CONFIG_DIR / "prompts" / f"{name}.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------- 运行上下文


@dataclass
class RunPaths:
    root: Path

    @property
    def audit(self) -> Path:
        return self.root / "audit.jsonl"

    @property
    def pages(self) -> Path:
        return self.root / "pages"

    def write_json(self, name: str, data) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


@dataclass
class Usage:
    by_role: dict[str, dict[str, int]] = field(default_factory=dict)

    def add(self, role: str, metrics) -> None:
        if not metrics:
            return
        if hasattr(metrics, "model_dump"):
            metrics = metrics.model_dump()
        slot = self.by_role.setdefault(role, {})
        for k, v in dict(metrics).items():
            if isinstance(v, (int, float)):
                slot[k] = slot.get(k, 0) + int(v)


# 三个调用模型的环节的函数签名
Planner = Callable[[BriefingBrief], ResearchPlan]
Researcher = Callable[[BriefingBrief, Dimension, PlannedDimension, str], FactTable]  # 最后一个参数是返工意见
Synthesizer = Callable[[BriefingBrief, list[Fact], dict[str, list[str]], str], str]


# ---------------------------------------------------------------- 默认实现（真的调模型）


def _llm(model: str):
    from .crewai_glue import build_llm

    # 不设 temperature：推理模型（o 系列、GPT-6 Astra）不接受这个参数
    return build_llm(model, load_settings().get("llm_options", {}).get(model, {}))


def make_planner(models: dict[str, str], usage: Usage) -> Planner:
    def run(brief: BriefingBrief) -> ResearchPlan:
        from crewai import Agent

        agent = Agent(role="研究规划员", goal="把 brief 拆成可检索的具体问题", backstory=read_prompt("planner"),
                      llm=_llm(models["planner"]), verbose=False)
        msg = (
            f"Brief：\n{brief.model_dump_json(indent=2)}\n\n"
            f"可用车型名（只能原样使用）：{brief.entities}\n"
            f"维度 key 必须是：{[d.key for d in brief.dimensions]}"
        )
        out = agent.kickoff(msg, response_format=ResearchPlan)
        usage.add("planner", getattr(out, "usage_metrics", None))
        return out.pydantic
    return run


def make_researcher(models: dict[str, str], usage: Usage, paths: RunPaths) -> Researcher:
    def run(brief: BriefingBrief, dim: Dimension, planned: PlannedDimension, feedback: str) -> FactTable:
        from crewai import Agent
        from crewai.mcp import MCPServerStdio

        from .crewai_glue import restore_tool_names

        # 每个分支起自己的 MCP server 进程，审计日志里按 BRIEFING_BRANCH 区分
        server = MCPServerStdio(
            command=sys.executable,
            args=["-m", "src.briefing_flow.mcp_server"],
            env={
                **os.environ,
                "PYTHONPATH": str(REPO_ROOT),
                "BRIEFING_BRANCH": dim.key,
                "BRIEFING_AUDIT_LOG": str(paths.audit.resolve()),
                "BRIEFING_PAGE_CACHE": str(paths.pages.resolve()),
            },
        )
        agent = Agent(role=f"研究员：{dim.name}", goal="交一张每条都能被代码核对的事实表",
                      backstory=read_prompt("researcher"), llm=_llm(models["researcher"]),
                      max_iter=25, verbose=False)
        agent.tools = restore_tool_names(agent.get_mcp_tools([server]))
        msg = (
            f"维度：{dim.name}（key={dim.key}）\n车型范围：{planned.entities}\n"
            f"优先站点：{dim.site_hints}\n背景：{brief.notes}\n\n要回答的问题：\n"
            + "\n".join(f"- {q}" for q in planned.questions)
        )
        if feedback:
            msg += f"\n\n上一版事实表没通过代码质检。只处理下面列出的问题，已通过的事实代码会保留：\n{feedback}"
        # 不用 response_format：带工具时 CrewAI 会另起一次模型调用把文字转成表格，那次调用看不到网页，
        # 会改写摘录甚至删掉事实。让研究员直接交 JSON，由代码解析。
        out = agent.kickoff(msg)
        usage.add(f"researcher:{dim.key}", getattr(out, "usage_metrics", None))
        return parse_fact_table(out.raw, dim.key)
    return run


def parse_fact_table(raw: str, dimension: str) -> FactTable:
    """从研究员的最终回答里取出 JSON。解析不了就报错，由返工机制重来，不猜、不补。"""
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end < start:
        raise ValueError(f"最终回答里没有 JSON：{raw[:200]}")
    data = json.loads(raw[start:end + 1])
    return FactTable.model_validate({**data, "dimension": dimension})


def make_synthesizer(models: dict[str, str], usage: Usage) -> Synthesizer:
    def run(brief: BriefingBrief, facts: list[Fact], gaps: dict[str, list[str]], feedback: str) -> str:
        from crewai import Agent

        agent = Agent(role="Senior analyst, ICV Intelligence", goal="Write a fact-traceable management briefing",
                      backstory=read_prompt("synthesizer"), llm=_llm(models["synthesizer"]), verbose=False)
        fact_lines = "\n".join(
            f"[F{i + 1}] {f.entity} | {f.attribute} | {f.value} | {f.source_type} | {f.source_url}\n      quote: {f.quote}"
            for i, f in enumerate(facts)
        )
        gap_lines = "\n".join(f"- {k}: {g}" for k, gs in gaps.items() for g in gs) or "（无）"
        msg = (
            f"Target vehicle: {brief.target} (launched {brief.launch_date})\n"
            f"Competitors: {brief.competitors}\nVW reference models: {brief.vw_reference}\n"
            f"Audience: {brief.audience}\nContext: {brief.notes}\n\n"
            f"VERIFIED FACTS:\n{fact_lines}\n\nKNOWN GAPS:\n{gap_lines}"
        )
        if feedback:
            msg += f"\n\nYour previous draft failed the code check. Fix exactly these problems:\n{feedback}"
        out = agent.kickoff(msg)
        usage.add("synthesizer", getattr(out, "usage_metrics", None))
        return out.raw
    return run


# ---------------------------------------------------------------- 纯逻辑（可离线测试）


class PlanScopeError(ValueError):
    pass


def validate_plan(brief: BriefingBrief, plan: ResearchPlan) -> ResearchPlan:
    """规划不许越界：维度必须对上 brief，车型只能用 brief 里的原名。越界的车型直接剔除并记录。"""
    allowed = set(brief.entities)
    keys = {d.key for d in brief.dimensions}
    by_key = {p.key: p for p in plan.dimensions if p.key in keys}
    missing = keys - by_key.keys()
    if missing:
        raise PlanScopeError(f"规划缺少维度 {sorted(missing)}")
    cleaned = []
    for d in brief.dimensions:
        p = by_key[d.key]
        ents = [e for e in p.entities if e in allowed] or [brief.target]
        cleaned.append(PlannedDimension(key=d.key, questions=p.questions or d.questions, entities=ents))
    return ResearchPlan(dimensions=cleaned)


@dataclass
class BranchResult:
    key: str
    table: FactTable
    check: TableCheck
    attempts: list[dict]

    @property
    def ok(self) -> bool:
        """每一轮都报错、从来没做过质检的分支不算通过（空的 TableCheck 没有问题，但那不等于合格）。"""
        return self.check.ok and any("error" not in a for a in self.attempts)


def _fact_key(f: Fact) -> tuple[str, str, str, str]:
    return (f.entity, f.attribute.strip(), f.value.strip(), f.source_url.strip())


def merge_kept(kept: list[Fact], table: FactTable) -> FactTable:
    """已通过的事实由代码保留在前面，这一轮新交的接在后面，重复的不要。gaps 以最新一轮为准。"""
    seen = {_fact_key(f) for f in kept}
    fresh = []
    for f in table.facts:
        if _fact_key(f) not in seen:
            seen.add(_fact_key(f))
            fresh.append(f)
    return FactTable(dimension=table.dimension, facts=[*kept, *fresh], gaps=table.gaps)


def rework_feedback(table: FactTable, check: TableCheck, fetched: set[str]) -> str:
    """返工意见要自带上下文：每次返工都是新的 agent，看不到上一版表格，只说“第N条错了”它没法改。"""
    by_fact: dict[int, list[str]] = {}
    general: list[str] = []
    for i in check.issues:
        if i.severity != SEVERE:
            continue
        (general if i.fact_index is None else by_fact.setdefault(i.fact_index, [])).append(f"[{i.code}] {i.message}")
    lines = []
    if check.passed_facts:
        lines.append("已通过并由代码保留的事实（不用重交）：")
        lines += [f"- {f.entity} | {f.attribute} | {f.value}" for f in verified_facts(table, check)]
    if by_fact:
        lines.append("没通过的事实（改好后重交，改不了就换来源或写进 gaps）：")
        for idx, msgs in by_fact.items():
            f = table.facts[idx]
            lines.append(f"- {f.entity} | {f.attribute} | {f.value} | {f.source_url} | 摘录：{f.quote[:200]}")
            lines += [f"    问题：{m}" for m in msgs]
    if general:
        lines.append("整张表的问题：")
        lines += [f"- {m}" for m in general]
    if fetched:
        lines.append("本分支已成功打开过的页面（可以直接用 find_in_page 查原文）：")
        lines += [f"- {u}" for u in sorted(fetched)]
    return "\n".join(lines)


def run_branch(brief: BriefingBrief, dim: Dimension, planned: PlannedDimension, researcher: Researcher,
               paths: RunPaths, max_retries: int) -> BranchResult:
    """一个维度：调研，质检，没过就带着问题清单返工。通过的事实跨轮保留，返工只补没过的部分。"""
    feedback = ""
    attempts: list[dict] = []
    kept: list[Fact] = []
    table = FactTable(dimension=dim.key)
    check = TableCheck(dimension=dim.key)
    for attempt in range(max_retries + 1):
        t0 = time.time()
        try:
            new_table = researcher(brief, dim, planned, feedback)
        except Exception as exc:  # noqa: BLE001  一个分支崩了不该拖垮其他分支
            attempts.append({"attempt": attempt, "error": repr(exc)[:300], "seconds": round(time.time() - t0, 1)})
            feedback = "\n".join(x for x in (feedback, f"上一次运行出错：{exc!r}"[:500]) if x)
            continue
        n_kept = len(kept)
        table = merge_kept(kept, new_table)
        fetched = load_fetched_urls(paths.audit, branch=dim.key)
        check = check_table(table, planned.entities, fetched, paths.pages)
        attempts.append({
            "attempt": attempt, "seconds": round(time.time() - t0, 1), "n_facts": len(table.facts),
            "n_kept": n_kept, "n_passed": len(check.passed_facts), "n_severe": check.n_severe,
            "issue_codes": sorted({i.code for i in check.issues}),
        })
        paths.write_json(f"facts_{dim.key}_try{attempt}.json", table.model_dump())
        paths.write_json(f"check_{dim.key}_try{attempt}.json", check.to_dict())
        kept = verified_facts(table, check)
        if check.ok:
            break
        feedback = rework_feedback(table, check, fetched)
    return BranchResult(key=dim.key, table=table, check=check, attempts=attempts)


class BriefingState(BaseModel):
    run_dir: str = ""
    plan: dict = Field(default_factory=dict)
    facts: list[dict] = Field(default_factory=list)
    gaps: dict[str, list[str]] = Field(default_factory=dict)
    briefing: str = ""
    briefing_ok: bool = False
    summary: dict = Field(default_factory=dict)


class BriefingFlow(Flow[BriefingState]):
    def __init__(self, brief: BriefingBrief, run_dir: Path, *, planner: Planner, researcher: Researcher,
                 synthesizer: Synthesizer, settings: dict | None = None, models: dict | None = None,
                 usage: Usage | None = None):
        super().__init__()
        self.brief = brief
        self.paths = RunPaths(Path(run_dir))
        self.planner, self.researcher, self.synthesizer = planner, researcher, synthesizer
        self.settings = settings or load_settings()
        self.models = models or {}
        self.usage = usage or Usage()
        self._t0 = time.time()
        self._branches: list[BranchResult] = []

    @start()
    def plan(self):
        self.state.run_dir = str(self.paths.root)
        plan = validate_plan(self.brief, self.planner(self.brief))
        self.state.plan = plan.model_dump()
        self.paths.write_json("plan.json", plan.model_dump())
        return plan

    @listen(plan)
    def research(self, plan: ResearchPlan):
        planned = {p.key: p for p in plan.dimensions}
        dims = self.brief.dimensions
        retries = int(self.settings.get("max_branch_retries", 2))
        workers = min(int(self.settings.get("max_parallel", 4)), len(dims))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(run_branch, self.brief, d, planned[d.key], self.researcher, self.paths, retries)
                       for d in dims]
            self._branches = [f.result() for f in futures]

        facts: list[Fact] = []
        for br in self._branches:
            facts.extend(verified_facts(br.table, br.check))
            gaps = list(br.table.gaps)
            if all("error" in a for a in br.attempts):
                gaps.append("research branch failed to run, nothing was checked")
            elif not br.check.ok:
                gaps.append(f"{len(br.check.failed_facts)} facts dropped after failing code checks")
            self.state.gaps[br.key] = gaps
        fact_dicts = [f.model_dump() for f in facts]
        self.state.facts = fact_dicts
        self.paths.write_json("verified_facts.json", fact_dicts)
        return facts

    @listen(research)
    def synthesize(self, facts: list[Fact]):
        rewrites = int(self.settings.get("max_briefing_rewrites", 1))
        feedback = ""
        checks = []
        md = ""
        for attempt in range(rewrites + 1):
            md = self.synthesizer(self.brief, facts, self.state.gaps, feedback)
            chk = check_briefing(md, facts, REQUIRED_SECTIONS)
            checks.append({"attempt": attempt, **chk.to_dict()})
            (self.paths.root / f"briefing_try{attempt}.md").write_text(md, encoding="utf-8")
            if chk.ok:
                break
            feedback = chk.feedback()
        self.state.briefing = md
        self.state.briefing_ok = checks[-1]["ok"]
        self.paths.write_json("briefing_checks.json", checks)
        (self.paths.root / "briefing.md").write_text(md, encoding="utf-8")
        return checks

    @listen(synthesize)
    def finish(self, checks: list[dict]):
        last = checks[-1]
        summary = {
            "case_id": self.brief.case_id,
            "architecture": "v2-flow",
            "models": self.models,
            "seconds": round(time.time() - self._t0, 1),
            "branches": {b.key: {"attempts": b.attempts, "final_ok": b.ok,
                                 "facts_passed": len(b.check.passed_facts),
                                 "facts_failed": len(b.check.failed_facts)} for b in self._branches},
            "verified_facts": len(self.state.facts),
            "gaps": dict(self.state.gaps),
            "briefing_rewrites": len(checks) - 1,
            "briefing_ok": last["ok"],
            "numbers_in_briefing": last["n_numbers"],
            "numbers_traced": last["n_traced"],
            "usage": self.usage.by_role,
        }
        self.state.summary = summary
        # 写文件用本地变量：Flow 的 state 是代理对象，直接 json.dumps 会得到空字典
        self.paths.write_json("run_summary.json", summary)
        return summary


def build_flow(brief: BriefingBrief, run_dir: Path, profile: str | None = None) -> BriefingFlow:
    models = resolve_models(profile)
    usage = Usage()
    paths = RunPaths(Path(run_dir))
    return BriefingFlow(
        brief, run_dir,
        planner=make_planner(models, usage),
        researcher=make_researcher(models, usage, paths),
        synthesizer=make_synthesizer(models, usage),
        models=models, usage=usage,
    )
