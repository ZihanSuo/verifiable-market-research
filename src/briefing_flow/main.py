"""运行 v2 简报流程。

    # 只检查配置和 brief，不调用任何 API
    PYTHONPATH=. python -m src.briefing_flow.main --brief briefs/v2/aura_l5_vs_qin_plus_ev.json --dry-run

    # 真跑（会花 OpenAI 和 Serper 的额度）
    PYTHONPATH=. python -m src.briefing_flow.main --brief briefs/v2/aura_l5_vs_qin_plus_ev.json --model-profile tiered
    PYTHONPATH=. python -m src.briefing_flow.main --brief briefs/v2/aura_l5_vs_qin_plus_ev.json --model-profile baseline
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

from .flow import REPO_ROOT, build_flow, resolve_models
from .models import BriefingBrief


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--brief", required=True)
    ap.add_argument("--model-profile", default=None, help="config/models.yaml 里的 profile，例如 baseline、tiered")
    ap.add_argument("--out", default="outputs_v2")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    load_dotenv(REPO_ROOT / ".env")
    brief = BriefingBrief.load(Path(args.brief))
    models = resolve_models(args.model_profile)
    profile = args.model_profile or "default"
    run_dir = Path(args.out) / brief.case_id / f"{datetime.now():%Y%m%d_%H%M%S}_{profile}"

    print(f"case: {brief.case_id}\nentities: {brief.entities}\nmodels: {models}\nrun_dir: {run_dir}")
    if args.dry_run:
        print("dry run：配置和 brief 都能读，没有调用 API。")
        return

    flow = build_flow(brief, run_dir, args.model_profile)
    summary = flow.kickoff()
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
