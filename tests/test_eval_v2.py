"""eval_v2 打分器：空目录与带假链接的目录。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from experiments.eval_v2 import RESEARCH_FILES, score_dir


def test_score_empty_dir(tmp_path: Path) -> None:
    row = score_dir(tmp_path, locale="th")
    assert row["files_present"] == []
    assert row["files_missing"] == list(RESEARCH_FILES)
    assert row["citation_urls"] == 0
    assert row["citation_severe"] == 0
    assert row["e2e_file_rate"] == 0
    assert row["zero_url_trap"] is False


def test_score_fake_citation(tmp_path: Path) -> None:
    (tmp_path / "market_feasibility.md").write_text(
        "市场规模约 25%。来源：https://www.example.com/report\n",
        encoding="utf-8",
    )
    row = score_dir(tmp_path, locale="th")
    assert "market_feasibility.md" in row["files_present"]
    assert row["citation_urls"] >= 1
    assert row["citation_severe"] >= 1
    assert row["e2e_file_rate"] == 0.25
    assert row["zero_url_trap"] is False
