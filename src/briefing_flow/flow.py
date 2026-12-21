"""v2：并行调研、串行综合、定点返工。

v1 的问题：任务一个接一个跑，后面的任务把前面所有输出都塞进上下文。
前面写错的数字会被后面直接沿用；价格、技术、政策这些互不依赖的部分也被迫排队。

v2 的五步：
1. plan        规划员把每个维度要查的问题列出来；对比范围由 brief 固定，代码校验不许越界
2. research    4个研究员并行，各自只看到自己的维度，交结构化事实表
3. （分支内）   每张事实表单独过代码质检，没过的分支带着问题清单返工，其他分支不重跑
4. synthesize  分析师只拿通过质检的事实写简报，没有搜索工具
5. final_check 代码核对简报里每个数字都能追溯到被引用的事实，没过就带问题重写一次

为了能离线测试，规划、调研、成稿三个调用模型的环节都可以注入替身（见 tests/test_briefing_flow.py）。
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import yaml
from crewai.flow.flow import Flow, listen, start
from pydantic import BaseModel, Field

from .checks import (SEVERE, TableCheck, check_briefing, check_recommendations, check_table,
                     load_fetched_urls, verified_facts)
from .compare import build_comparison, computed_facts, insert_tables, metric_instructions
from .models import BriefingBrief, Dimension, Fact, FactTable, PlannedDimension, ResearchPlan
from .search import QUOTA

PKG_DIR = Path(__file__).resolve().parent
REPO_ROOT = PKG_DIR.parents[1]
CONFIG_DIR = PKG_DIR / "config"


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


def render_prompt(name: str, brief: BriefingBrief) -> str:
    """把 brief 里的行业内容填进提示词。核对规则写在模板里，brief 改不了。

    漏填的占位符直接报错，不让半成品提示词发给模型。"""
    w = brief.wording
    fills = {
        "industry": brief.industry, "object": w.object, "object_en": w.object_en, "price": w.price, "target": brief.target,
        "version_fields": w.version_fields, "version_label_example": f"{w.version_label_example}，" if w.version_label_example else "",
        "price_pages": w.price_pages, "analyst_role": brief.analyst_role, "audience": brief.audience, "task_en": brief.task_en,
        "money_label": brief.money.label, "sections": "\n".join(f"## {s}" for s in brief.sections),
    }
    text = re.sub(r"\{\{(\w+)\}\}", lambda m: fills[m.group(1)], read_prompt(name))
    return text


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


    def read_json(self, name: str):
        path = self.root / name
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


@dataclass
class Usage:
    """按角色累计 token。给了 save 就每次调用后落盘，运行中途崩了也不丢。4个分支并行写，要加锁。"""

    by_role: dict[str, dict[str, int]] = field(default_factory=dict)
    save: Callable[[dict], None] | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add(self, role: str, metrics) -> None:
        if not metrics:
            return
        if hasattr(metrics, "model_dump"):
            metrics = metrics.model_dump()
        with self._lock:
            slot = self.by_role.setdefault(role, {})
            for k, v in dict(metrics).items():
                if isinstance(v, (int, float)):
                    slot[k] = slot.get(k, 0) + int(v)
            if self.save:
                self.save(self.by_role)


# 三个调用模型的环节的函数签名
Planner = Callable[[BriefingBrief], ResearchPlan]
Researcher = Callable[[BriefingBrief, Dimension, PlannedDimension, str], FactTable]  # 最后一个参数是返工意见
Synthesizer = Callable[[BriefingBrief, list[Fact], dict[str, list[str]], str], str]


# ---------------------------------------------------------------- 默认实现（真的调模型）


def _llm(model: str):
    from .crewai_glue import build_llm

    # 不设 temperature：推理模型（o 系列、GPT-6 Astra）不接受这个参数
    return build_llm(model, load_settings().get("llm_options", {}).get(model, {}))


def _kickoff(agent, role: str, usage: Usage, msg: str, **kwargs):
    """调用 agent 并记用量。中途报错时，报错之前花掉的 token 也要记上。"""
    try:
        return agent.kickoff(msg, **kwargs)
    finally:
        usage.add(role, agent.llm.get_token_usage_summary())


def make_planner(models: dict[str, str], usage: Usage) -> Planner:
    def run(brief: BriefingBrief) -> ResearchPlan:
        from crewai import Agent

        agent = Agent(role="研究规划员", goal="把 brief 拆成可检索的具体问题", backstory=render_prompt("planner", brief),
                      llm=_llm(models["planner"]), verbose=False)
        msg = (
            f"Brief：\n{brief.model_dump_json(indent=2)}\n\n"
            f"可用{brief.wording.object}名（只能原样使用）：{brief.entities}\n"
            f"维度 key 必须是：{[d.key for d in brief.dimensions]}"
        )
        out = _kickoff(agent, "planner", usage, msg, response_format=ResearchPlan)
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
                "BRIEFING_COUNTRY": brief.market.country,
                "BRIEFING_LANGUAGE": brief.market.language,
                "BRIEFING_ONLY_LANGUAGE": "1" if brief.market.only_language else "",
                "BRIEFING_AUDIT_LOG": str(paths.audit.resolve()),
                "BRIEFING_PAGE_CACHE": str(paths.pages.resolve()),
            },
        )
        agent = Agent(role=f"研究员：{dim.name}", goal="交一张每条都能被代码核对的事实表",
                      backstory=render_prompt("researcher", brief), llm=_llm(models["researcher"]),
                      max_iter=25, verbose=False)
        agent.tools = restore_tool_names(agent.get_mcp_tools([server]))
        msg = (
            f"维度：{dim.name}（key={dim.key}）\n{brief.wording.object}范围：{planned.entities}\n"
            f"优先站点：{dim.site_hints}\n背景：{brief.notes}\n\n要回答的问题：\n"
            + "\n".join(f"- {q}" for q in planned.questions)
        )
        if dim.need_lineup:
            msg += "\n\n" + render_prompt("lineup", brief)
        if dim.need_metrics:
            msg += "\n\n" + metric_instructions(brief, dim.need_metrics)
        if feedback:
            msg += f"\n\n上一版事实表没通过代码质检。只处理下面列出的问题，已通过的事实代码会保留：\n{feedback}"
        # 不用 response_format：带工具时 CrewAI 会另起一次模型调用把文字转成表格，那次调用看不到网页，
        # 会改写摘录甚至删掉事实。让研究员直接交 JSON，由代码解析。
        out = _kickoff(agent, f"researcher:{dim.key}", usage, msg)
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

        agent = Agent(role="Senior analyst", goal="Write a fact-traceable management briefing",
                      backstory=render_prompt("synthesizer", brief), llm=_llm(models["synthesizer"]), verbose=False)
        fact_lines = "\n".join(
            f"[F{i + 1}] {'' if f.kind == 'fact' else f.kind.upper() + ' | '}{f.entity} | {f.attribute} | {f.value} | {f.source_type} | {f.source_url}\n      quote: {f.quote}"
            for i, f in enumerate(facts)
        )
        gap_lines = "\n".join(f"- {k}: {g}" for k, gs in gaps.items() for g in gs) or "（无）"
        msg = (
            f"Target {brief.wording.object_en}: {brief.target}{f' (launched {brief.launch_date})' if brief.launch_date else ''}\n"
            f"Competitors: {brief.competitors}\nThe reader's own reference {brief.wording.object_en}s: {brief.references}\n"
            f"English names: {brief.names_en}\n"
            f"Audience: {brief.audience}\nContext: {brief.notes}\n\n"
            f"VERIFIED FACTS:\n{fact_lines}\n\nKNOWN GAPS:\n{gap_lines}"
        )
        tables = build_comparison(brief, facts).text
        if tables:
            msg += f"\n\nTABLES that code will insert into the briefing (do not repeat them, interpret them):\n{tables}"
        if feedback:
            msg += f"\n\nYour previous draft failed the code check. Fix exactly these problems:\n{feedback}"
        out = _kickoff(agent, "synthesizer", usage, msg)
        return out.raw
    return run


# ---------------------------------------------------------------- 纯逻辑（可离线测试）


class PlanScopeError(ValueError):
    pass


def validate_plan(brief: BriefingBrief, plan: ResearchPlan) -> ResearchPlan:
    """规划不许越界：维度必须对上 brief，对象只能用 brief 里的原名。越界的直接剔除。"""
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
        if d.need_lineup or any(brief.metric(m).per_entity for m in d.need_metrics):
            ents = brief.entities  # 对比表要每个对象都有，规划员不能漏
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


class ResumeError(RuntimeError):
    pass


# 重试也没用的错误。遇到就停下来，留着返工次数，处理好以后用 --resume 接着跑
FATAL_API_ERRORS = ("insufficient_quota", "credit_balance_exhausted", "invalid_api_key", QUOTA)


def is_fatal(exc: Exception) -> bool:
    return any(code in repr(exc) for code in FATAL_API_ERRORS)


def search_quota_hit(audit: Path, since: float) -> bool:
    """这一轮调研期间有没有搜索因为额度用完而失败。"""
    if not audit.exists():
        return False
    recs = (json.loads(ln) for ln in audit.read_text(encoding="utf-8").splitlines() if QUOTA in ln)
    return any(r["ts"] >= since for r in recs)


def load_branch(paths: RunPaths, brief: BriefingBrief, dim: Dimension, entities: list[str]) -> tuple[BranchResult, int] | None:
    """读出一个分支已落盘的最后一版事实表，用当前规则重新质检。返回（分支结果, 最后一轮编号）。

    不直接采信旧的 check 文件：质检规则可能在中断期间改过。"""
    key = dim.key
    tries = {int(p.stem.rsplit("_try", 1)[1]) for p in paths.root.glob(f"facts_{key}_try*.json")}
    if not tries:
        return None
    last = max(tries)
    table = FactTable.model_validate(paths.read_json(f"facts_{key}_try{last}.json"))
    check = check_table(table, entities, load_fetched_urls(paths.audit, branch=key), paths.pages, brief, dim)
    attempts = paths.read_json(f"attempts_{key}.json")
    if attempts is None:  # 加断点续跑之前的运行没有这个文件，从质检文件里还原，耗时查不到
        attempts = []
        for n in sorted(tries):
            c = paths.read_json(f"check_{key}_try{n}.json")
            attempts.append({"attempt": n, "n_facts": len(c["passed_facts"]) + len(c["failed_facts"]),
                             "n_passed": len(c["passed_facts"]), "n_severe": c["n_severe"],
                             "issue_codes": sorted({i["code"] for i in c["issues"]})})
    return BranchResult(key=key, table=table, check=check, attempts=attempts), last


def run_branch(brief: BriefingBrief, dim: Dimension, planned: PlannedDimension, researcher: Researcher,
               paths: RunPaths, max_retries: int, resume: bool = False) -> BranchResult:
    """一个维度：调研，质检，没过就带着问题清单返工。通过的事实跨轮保留，返工只补没过的部分。

    resume=True 时从最后一版落盘的事实表接着来：已合格就不再调研，没合格就用剩下的返工次数。"""
    feedback = ""
    attempts: list[dict] = []
    kept: list[Fact] = []
    table = FactTable(dimension=dim.key)
    check = TableCheck(dimension=dim.key)
    first = 0
    saved = load_branch(paths, brief, dim, planned.entities) if resume else None
    if saved:
        prev, last = saved
        if prev.check.ok:
            return prev
        table, check, attempts, first = prev.table, prev.check, prev.attempts, last + 1
        kept = verified_facts(table, check)
        feedback = rework_feedback(table, check, load_fetched_urls(paths.audit, branch=dim.key))
    for attempt in range(first, max_retries + 1):
        t0 = time.time()
        try:
            new_table = researcher(brief, dim, planned, feedback)
        except Exception as exc:  # noqa: BLE001  一个分支崩了不该拖垮其他分支
            if is_fatal(exc):
                raise
            attempts.append({"attempt": attempt, "error": repr(exc)[:300], "seconds": round(time.time() - t0, 1)})
            paths.write_json(f"attempts_{dim.key}.json", attempts)
            feedback = "\n".join(x for x in (feedback, f"上一次运行出错：{exc!r}"[:500]) if x)
            continue
        if search_quota_hit(paths.audit, t0):
            # 2026-12-21 有一次搜索额度中途用完，模型照样跑完，花了5美元多，政策和销量是空的
            raise RuntimeError(f"{QUOTA}: 搜索额度用完了，充值或换服务后用 --resume 接着跑")
        n_kept = len(kept)
        table = merge_kept(kept, new_table)
        fetched = load_fetched_urls(paths.audit, branch=dim.key)
        check = check_table(table, planned.entities, fetched, paths.pages, brief, dim)
        attempts.append({
            "attempt": attempt, "seconds": round(time.time() - t0, 1), "n_facts": len(table.facts),
            "n_kept": n_kept, "n_passed": len(check.passed_facts), "n_severe": check.n_severe,
            "issue_codes": sorted({i.code for i in check.issues}),
        })
        paths.write_json(f"facts_{dim.key}_try{attempt}.json", table.model_dump())
        paths.write_json(f"check_{dim.key}_try{attempt}.json", check.to_dict())
        paths.write_json(f"attempts_{dim.key}.json", attempts)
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
                 usage: Usage | None = None, resume: bool = False):
        super().__init__()
        self.brief = brief
        self.paths = RunPaths(Path(run_dir))
        self.planner, self.researcher, self.synthesizer = planner, researcher, synthesizer
        self.settings = settings or load_settings()
        self.models = models or {}
        self.usage = usage or Usage()
        self._t0 = time.time()
        self._branches: list[BranchResult] = []
        self._resume = resume
        self._progress = {"seconds": 0.0, "sessions": 0, "usage_complete": True}
        if resume:
            self._load_progress()
        self._progress["sessions"] += 1
        self.usage.save = self._save_progress
        self._save_progress(self.usage.by_role)

    def _load_progress(self) -> None:
        """接上一次的耗时和用量。旧运行没有 progress.json，之前花的 token 查不到，标成不完整。"""
        check_resumable(self.paths)
        saved = self.paths.read_json("progress.json")
        if saved is None:
            self._progress.update(sessions=1, usage_complete=False)
            return
        if saved["models"] != self.models:
            raise ResumeError(f"模型和中断前不一致：之前 {saved['models']}，现在 {self.models}")
        self._progress = {k: saved[k] for k in self._progress}
        self.usage.by_role = saved["usage"]

    def _seconds(self) -> float:
        """各次运行的实际耗时之和，不含中断期间。"""
        return round(self._progress["seconds"] + time.time() - self._t0, 1)

    def _save_progress(self, by_role: dict) -> None:
        self.paths.write_json("progress.json", {**self._progress, "seconds": self._seconds(),
                                                "models": self.models, "usage": by_role})

    @start()
    def plan(self):
        self.state.run_dir = str(self.paths.root)
        saved = self.paths.read_json("plan.json") if self._resume else None
        plan = validate_plan(self.brief, ResearchPlan.model_validate(saved) if saved else self.planner(self.brief))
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
            futures = [pool.submit(run_branch, self.brief, d, planned[d.key], self.researcher, self.paths, retries,
                                   self._resume)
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
        # 到手价由代码算好接在后面，编号不影响前面的事实
        facts.extend(computed_facts(self.brief, facts))
        fact_dicts = [f.model_dump() for f in facts]
        self.state.facts = fact_dicts
        if self._resume and self.paths.read_json("verified_facts.json") != fact_dicts:
            # 事实变了，[F编号] 就对不上了，旧初稿不能接着用。改名留着，不删
            for old in self.paths.root.glob("briefing_try*.md"):
                old.rename(old.with_name(f"stale_{old.name}"))
        self.paths.write_json("verified_facts.json", fact_dicts)
        return facts

    @listen(research)
    def synthesize(self, facts: list[Fact]):
        rewrites = int(self.settings.get("max_briefing_rewrites", 1))
        feedback = ""
        checks = []
        md = ""
        comp = build_comparison(self.brief, facts)
        for attempt in range(rewrites + 1):
            draft = self.paths.root / f"briefing_try{attempt}.md"
            if self._resume and draft.exists():
                md = draft.read_text(encoding="utf-8")
            else:
                md = self.synthesizer(self.brief, facts, self.state.gaps, feedback)
                draft.write_text(md, encoding="utf-8")
            chk = check_briefing(md, facts, self.brief.required_sections, comp.text)
            chk.issues.extend(check_recommendations(md, facts))
            checks.append({"attempt": attempt, **chk.to_dict()})
            if chk.ok:
                break
            feedback = chk.feedback()
        md = insert_tables(md, comp, self.brief)
        self._comparison = comp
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
            "seconds": self._seconds(),
            "sessions": self._progress["sessions"],
            "usage_complete": self._progress["usage_complete"],
            "branches": {b.key: {"attempts": b.attempts, "final_ok": b.ok,
                                 "facts_passed": len(b.check.passed_facts),
                                 "facts_failed": len(b.check.failed_facts)} for b in self._branches},
            "verified_facts": sum(f["kind"] != "computed" for f in self.state.facts),
            "computed_facts": sum(f["kind"] == "computed" for f in self.state.facts),
            "conflicts": self._comparison.conflicts or [],
            "gaps": dict(self.state.gaps),
            "briefing_rewrites": len(checks) - 1,
            "briefing_ok": last["ok"],
            "numbers_in_briefing": last["n_numbers"],
            "numbers_traced": last["n_traced"],
            "weak_refs": last["weak_refs"],
            "usage": self.usage.by_role,
        }
        self.state.summary = summary
        # 写文件用本地变量：Flow 的 state 是代理对象，直接 json.dumps 会得到空字典
        self.paths.write_json("run_summary.json", summary)
        return summary


def check_resumable(paths: RunPaths) -> None:
    if not paths.root.is_dir():
        raise ResumeError(f"目录不存在：{paths.root}")
    if (paths.root / "run_summary.json").exists():
        raise ResumeError("这次运行已经完成，不需要续跑")
    if any(paths.root.glob("facts_*_try*.json")) and not paths.pages.is_dir():
        raise ResumeError("没有 pages/ 网页缓存，摘录没法重新核对。它不进仓库，只能在原来那台机器上续跑")


def resume_status(brief: BriefingBrief, paths: RunPaths, settings: dict) -> list[str]:
    """不调 API，说明续跑会接着做什么。"""
    check_resumable(paths)
    plan = paths.read_json("plan.json")
    if plan is None:
        return ["规划没做完，从头开始"]
    retries = int(settings.get("max_branch_retries", 2))
    lines = []
    dims = {d.key: d for d in brief.dimensions}
    for p in validate_plan(brief, ResearchPlan.model_validate(plan)).dimensions:
        saved = load_branch(paths, brief, dims[p.key], p.entities)
        if saved is None:
            lines.append(f"{p.key}：没有落盘的事实表，重新调研")
            continue
        br, last = saved
        n = f"通过{len(br.check.passed_facts)}条，作废{len(br.check.failed_facts)}条"
        if br.check.ok:
            lines.append(f"{p.key}：{n}，已合格，直接用")
        elif last >= retries:
            lines.append(f"{p.key}：{n}，返工次数已用完，只用通过的")
        else:
            lines.append(f"{p.key}：{n}，还能返工{retries - last}次")
    drafts = len(list(paths.root.glob("briefing_try*.md")))
    lines.append(f"成稿：已有{drafts}版初稿" if drafts else "成稿：还没写")
    return lines


def build_flow(brief: BriefingBrief, run_dir: Path, profile: str | None = None, resume: bool = False) -> BriefingFlow:
    models = resolve_models(profile)
    usage = Usage()
    paths = RunPaths(Path(run_dir))
    return BriefingFlow(
        brief, run_dir,
        planner=make_planner(models, usage),
        researcher=make_researcher(models, usage, paths),
        synthesizer=make_synthesizer(models, usage),
        models=models, usage=usage, resume=resume,
    )
