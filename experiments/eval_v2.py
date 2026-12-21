"""Eval v2：冻结评测协议的机械打分器。

对照实验（单 Prompt vs research_only）还没跑。这个脚本先能对**已经归档的目录**
算出五项指标，保证数字来自同一套尺子。

    PYTHONPATH=. python experiments/eval_v2.py freeze
    PYTHONPATH=. python experiments/eval_v2.py score outputs/花知晓/backup_v4 --locale th
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.marketing_crew.citation_check import check_files
from src.marketing_crew.scoring_check import check_scoring_files

RESEARCH_FILES = (
    "market_feasibility.md",
    "evidence_gap_fill.md",
    "market_expansion.md",
    "competitor_battlecard.md",
)

SKIP_NAMES = {"CHANGELOG.md", "final_review.md", "run.log"}

CASES = [
    {
        "id": "flowerknows_th",
        "label": "花知晓 → 泰国",
        "brief": "briefs/flowerknows_thailand.json",
        "locale": "th",
        "freeze_dir": "outputs/花知晓/backup_v4",
        "role": "freeze_demo",
    },
    {
        "id": "herbeast_uk",
        "label": "东边野兽 → 英国",
        "brief": "briefs/herbeast_uk_v2.json",
        "locale": "uk",
        "freeze_dir": "outputs/东边野兽/backup_v8",
        "role": "freeze_demo",
    },
    {
        "id": "roborock_de",
        "label": "石头科技 → 德国",
        "brief": "briefs/roborock_germany.json",
        "locale": "de",
        "freeze_dir": "outputs/石头科技/v1",
        "role": "freeze_demo",
    },
]


def _research_paths(directory: Path) -> list[Path]:
    found: list[Path] = []
    for name in RESEARCH_FILES:
        path = directory / name
        if path.is_file():
            found.append(path)
    if found:
        return found
    return sorted(
        p
        for p in directory.glob("*.md")
        if p.name not in SKIP_NAMES and p.is_file()
    )


def score_dir(directory: Path, locale: str = "") -> dict:
    """对一个产出目录计算五项机械指标。不发网络、不调模型。"""
    directory = directory.resolve()
    paths = _research_paths(directory)
    present = [p.name for p in paths]
    missing = [n for n in RESEARCH_FILES if n not in present]

    citation = check_files(paths, expected_locale=locale) if paths else None
    scoring = check_scoring_files(paths) if paths else []

    urls = citation.total_urls if citation else 0
    severe = citation.total_errors if citation else 0
    warnings = citation.total_warnings if citation else 0
    scoring_errors = sum(len(r.errors) for r in scoring)
    scoring_tables = sum(1 for r in scoring if r.found_table)

    density = None
    if urls:
        density = round(10.0 * severe / urls, 2)

    return {
        "dir": str(directory.relative_to(ROOT)) if ROOT in directory.parents or directory == ROOT else str(directory),
        "locale": locale,
        "files_expected": list(RESEARCH_FILES),
        "files_present": present,
        "files_missing": missing,
        "e2e_file_rate": round(len([n for n in RESEARCH_FILES if n in present]) / len(RESEARCH_FILES), 2),
        "citation_urls": urls,
        "citation_severe": severe,
        "citation_warnings": warnings,
        "citation_density": density,
        "zero_url_trap": bool(paths) and urls == 0,
        "scoring_tables": scoring_tables,
        "scoring_errors": scoring_errors,
        "wall_clock_sec": None,
        "token_cost_usd": None,
    }


def render_table(rows: list[dict]) -> str:
    headers = [
        "case",
        "urls",
        "severe",
        "density",
        "scoring_err",
        "e2e_files",
        "zero_url",
    ]
    lines = [" | ".join(headers), " | ".join("---" for _ in headers)]
    for row in rows:
        e2e = f"{len(row['files_present'])}/{len(RESEARCH_FILES)}"
        density = "—" if row["citation_density"] is None else str(row["citation_density"])
        trap = "YES" if row["zero_url_trap"] else "no"
        lines.append(
            " | ".join(
                [
                    row.get("label") or row.get("id") or row["dir"],
                    str(row["citation_urls"]),
                    str(row["citation_severe"]),
                    density,
                    str(row["scoring_errors"]),
                    e2e,
                    trap,
                ]
            )
        )
    return "\n".join(lines)


def _cmd_score(args: argparse.Namespace) -> int:
    directory = Path(args.directory)
    if not directory.is_dir():
        print(f"not a directory: {directory}", file=sys.stderr)
        return 2
    row = score_dir(directory, locale=args.locale)
    print(json.dumps(row, ensure_ascii=False, indent=2))
    return 0


def _cmd_freeze(args: argparse.Namespace) -> int:
    rows = []
    for case in CASES:
        directory = ROOT / case["freeze_dir"]
        row = score_dir(directory, locale=case["locale"])
        row["id"] = case["id"]
        row["label"] = case["label"]
        row["role"] = case["role"]
        row["brief"] = case["brief"]
        rows.append(row)

    out_path = ROOT / "experiments" / "eval_v2_freeze.json"
    payload = {
        "protocol": "docs/eval_protocol.md",
        "note": "Frozen demo packs scored with current citation_check / scoring_check. Not the single-prompt contrast.",
        "cases": rows,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(render_table(rows))
    print(f"\nwrote {out_path.relative_to(ROOT)}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Eval v2 mechanical scorer")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_score = sub.add_parser("score", help="Score one output directory")
    p_score.add_argument("directory")
    p_score.add_argument("--locale", default="")
    p_score.set_defaults(func=_cmd_score)

    p_freeze = sub.add_parser("freeze", help="Score the three frozen demo packs")
    p_freeze.set_defaults(func=_cmd_freeze)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
