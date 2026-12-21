"""运行 v2 简报流程。

    # 只检查配置和 brief，不调用任何 API
    PYTHONPATH=. python -m src.briefing_flow.main --brief briefs/v2/aura_l5_vs_qin_plus_ev.json --dry-run

    # 上次中途断了，从断点接着跑（加 --dry-run 只看会接着做什么）
    PYTHONPATH=. python -m src.briefing_flow.main --brief briefs/v2/aura_l5_vs_qin_plus_ev.json --resume outputs_v2/<case>/<run>

    # 真跑（会花 OpenAI 和 Serper 的额度）
    PYTHONPATH=. python -m src.briefing_flow.main --brief briefs/v2/aura_l5_vs_qin_plus_ev.json --model-profile tiered
    PYTHONPATH=. python -m src.briefing_flow.main --brief briefs/v2/aura_l5_vs_qin_plus_ev.json --model-profile baseline
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

from .flow import REPO_ROOT, RunPaths, build_flow, is_fatal, load_settings, resolve_models, resume_status
from .models import BriefingBrief
from .search import check_config


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--brief", required=True)
    ap.add_argument("--model-profile", default=None, help="config/models.yaml 里的 profile，例如 baseline、tiered")
    ap.add_argument("--out", default="outputs_v2")
    ap.add_argument("--resume", default=None, metavar="RUN_DIR", help="从中断的运行目录接着跑，模型配置沿用目录名里的 profile")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    load_dotenv(REPO_ROOT / ".env")
    brief = BriefingBrief.load(Path(args.brief))
    if args.resume:
        run_dir = Path(args.resume)
        profile = run_dir.resolve().name.split("_", 2)[-1]
        if run_dir.resolve().parent.name != brief.case_id:
            ap.error(f"{run_dir} 不是 {brief.case_id} 的运行目录")
        if args.model_profile not in (None, profile):
            ap.error(f"这次运行用的是 {profile}，不能换成 {args.model_profile} 续跑")
        args.model_profile = None if profile == "default" else profile
    else:
        profile = args.model_profile or "default"
        run_dir = Path(args.out) / brief.case_id / f"{datetime.now():%Y%m%d_%H%M%S}_{profile}"
    models = resolve_models(args.model_profile)

    print(f"case: {brief.case_id}\nentities: {brief.entities}\nmodels: {models}\nrun_dir: {run_dir}")
    if args.resume:
        print("续跑：\n  " + "\n  ".join(resume_status(brief, RunPaths(run_dir), load_settings())))
    os.environ.update(BRIEFING_COUNTRY=brief.market.country, BRIEFING_LANGUAGE=brief.market.language)
    print(f"搜索：{check_config()}，优先 {brief.market.country} / {brief.market.language}")
    if args.dry_run:
        print("dry run：配置和 brief 都能读，没有调用 API。")
        return

    flow = build_flow(brief, run_dir, args.model_profile, resume=bool(args.resume))
    try:
        summary = flow.kickoff()
    except Exception as exc:
        why = "OpenAI 或搜索服务的额度、密钥有问题，处理好以后" if is_fatal(exc) else "运行中断，"
        print(f"\n{why}可以接着跑：\nPYTHONPATH=. python -m src.briefing_flow.main --brief {args.brief} --resume {run_dir}")
        raise
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    from .export import export_run
    print("Word：", export_run(run_dir, f"{brief.names_en.get(brief.target, brief.target)}: launch briefing"))


if __name__ == "__main__":
    main()
