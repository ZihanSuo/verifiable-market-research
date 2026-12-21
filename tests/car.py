"""测试共用的汽车 brief。章节和指标现在都来自 brief，不再是代码里的常量。"""

from pathlib import Path

from src.briefing_flow.models import BriefingBrief

CAR_PATH = Path(__file__).resolve().parents[1] / "briefs" / "v2" / "aura_l5_vs_qin_plus_ev.json"
CAR = BriefingBrief.load(CAR_PATH)
REQUIRED_SECTIONS = CAR.required_sections
