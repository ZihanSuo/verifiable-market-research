"""汇总 v2 运行：指标、作废原因、按网站的抓取成败、估算花费。只读文件，不调 API。

    PYTHONPATH=. python experiments/v2_report.py outputs_v2/<case>/<run> [更多 run 目录]
    PYTHONPATH=. python experiments/v2_report.py --all          # 所有 run，再加合计

花费按 models.yaml 里 pricing 的官方价算。没写完 run_summary.json 的运行（中途报错）没有
token 记录，会单独列出来，不会当成0元。
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

import yaml

REPO = Path(__file__).resolve().parents[1]
SETTINGS = REPO / "src" / "briefing_flow" / "config" / "models.yaml"


def pricing() -> dict:
    return yaml.safe_load(SETTINGS.read_text(encoding="utf-8")).get("pricing_usd_per_1m", {})


def cost_usd(summary: dict, prices: dict) -> float:
    total = 0.0
    for role, u in summary.get("usage", {}).items():
        model = summary["models"].get(role.split(":")[0], "")
        p = prices[model]
        cached = u.get("cached_prompt_tokens", 0)
        total += ((u.get("prompt_tokens", 0) - cached) * p["input"] + cached * p["cached_input"]
                  + u.get("completion_tokens", 0) * p["output"]) / 1e6
    return total


def read_audit(run: Path) -> list[dict]:
    path = run / "audit.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def drop_reasons(run: Path) -> tuple[Counter, Counter]:
    """返回（所有轮次的问题数, 每个分支最后一轮的问题数）。"""
    every, final = Counter(), Counter()
    last: dict[str, tuple[int, list[str]]] = {}
    for path in sorted(run.glob("check_*_try*.json")):
        dim, attempt = path.stem[len("check_"):].rsplit("_try", 1)
        codes = [i["code"] for i in json.loads(path.read_text(encoding="utf-8"))["issues"] if i["severity"] == "severe"]
        every.update(codes)
        if int(attempt) >= last.get(dim, (-1, []))[0]:
            last[dim] = (int(attempt), codes)
    for _, codes in last.values():
        final.update(codes)
    return every, final


def fetch_stats(runs: list[Path]) -> dict[str, Counter]:
    stats: dict[str, Counter] = {}
    for run in runs:
        for r in read_audit(run):
            if r["tool"] == "fetch_page" and not r.get("skipped"):  # 被拒后主动跳过的不算请求
                host = urlsplit(r["url"]).netloc
                stats.setdefault(host, Counter())["ok" if r["ok"] else "fail"] += 1
    return stats


def entities_covered(run: Path, key: str) -> set[str]:
    tries = sorted(run.glob(f"facts_{key}_try*.json"), key=lambda p: int(p.stem.rsplit("_try", 1)[1]))
    if not tries:
        return set()
    facts = json.loads(tries[-1].read_text(encoding="utf-8"))["facts"]
    check = json.loads((run / tries[-1].name.replace("facts_", "check_")).read_text(encoding="utf-8"))
    return {facts[i]["entity"] for i in check["passed_facts"]}


def report(run: Path, prices: dict) -> float | None:
    print(f"\n=== {run.name}")
    summary_path = run / "run_summary.json"
    if not summary_path.exists():
        progress = run / "progress.json"
        if not progress.exists():
            print("没有 run_summary.json，运行没走完，花费未知")
            return None
        p = json.loads(progress.read_text(encoding="utf-8"))
        cost = cost_usd(p, prices)
        print(f"运行没走完，已花费${cost:.4f}" + ("" if p["usage_complete"] else "（只含续跑部分）"))
        return cost
    s = json.loads(summary_path.read_text(encoding="utf-8"))
    scope = {d["key"]: d["entities"] for d in json.loads((run / "plan.json").read_text(encoding="utf-8"))["dimensions"]}
    for key, b in s["branches"].items():
        covered = entities_covered(run, key)
        print(f"{key:13s} 通过{b['facts_passed']:3d} 作废{b['facts_failed']:3d} 返工{len(b['attempts']) - 1} "
              f"有事实的车型{len(covered)}/{len(scope[key])} ok={b['final_ok']}"
              + "".join(f" 报错:{a['error'][:80]}" for a in b["attempts"] if "error" in a))
    every, final = drop_reasons(run)
    print("问题（所有轮次）", dict(every))
    print("问题（最后一轮）", dict(final))
    cost = cost_usd(s, prices)
    tokens = sum(u.get("total_tokens", 0) for u in s["usage"].values())
    print(f"简报 ok={s['briefing_ok']} 数字{s['numbers_traced']}/{s['numbers_in_briefing']} 重写{s['briefing_rewrites']} "
          f"耗时{s['seconds']}s token={tokens} 花费${cost:.4f}"
          + ("" if s.get("usage_complete", True) else "（只含续跑部分，中断前的用量没有记录）"))
    if s.get("weak_refs"):
        print("终稿引用了、摘录可能撑不起来的事实，要人看", [f"F{n}" for n in s["weak_refs"]])
    tools = Counter((r["tool"], r["ok"]) for r in read_audit(run))
    print("工具调用", {f"{t}{'' if ok else '失败'}": n for (t, ok), n in sorted(tools.items())})
    return cost


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", nargs="*")
    ap.add_argument("--all", action="store_true")
    args = ap.parse_args()
    runs = [Path(r) for r in args.runs]
    if args.all:
        runs = sorted(p for p in (REPO / "outputs_v2").glob("*/*") if (p / "audit.jsonl").exists() and p.parent.name != "_scratch")
    prices = pricing()
    costs = [report(r, prices) for r in runs]
    print(f"\n合计 ${sum(c for c in costs if c is not None):.4f}，另有{costs.count(None)}次没有花费记录")
    print("按网站的 fetch_page：")
    for host, c in sorted(fetch_stats(runs).items(), key=lambda kv: -sum(kv[1].values())):
        print(f"  {host:40s} 成功{c['ok']:3d} 失败{c['fail']:3d}")


if __name__ == "__main__":
    main()
