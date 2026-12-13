"""予想スキル同梱 forecast_ledger.py の凍結保護・SHA-256連携・集計を検証する。"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_SCRIPT_PATH = (
    Path(__file__).resolve().parent.parent
    / ".agents"
    / "skills"
    / "jra-race-forecast"
    / "scripts"
    / "forecast_ledger.py"
)


def _load_ledger() -> object:
    spec = importlib.util.spec_from_file_location("forecast_ledger", _SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_ensure_archive_creates_gitignore_and_directory(tmp_path: Path) -> None:
    ledger = _load_ledger()
    archive_dir = tmp_path / "archive"
    result = ledger.ensure_archive(archive_dir)
    assert result["gitignore_ok"] is True
    assert (archive_dir / "forecasts").is_dir()
    assert (archive_dir / ".gitignore").read_text(encoding="utf-8") == "*\n"

    bad_dir = tmp_path / "bad_archive"
    bad_dir.mkdir()
    (bad_dir / ".gitignore").write_text("*.tmp\n", encoding="utf-8")
    with pytest.raises(ValueError, match="archive/.gitignore"):
        ledger.ensure_archive(bad_dir)


def test_freeze_lifecycle_enforces_immutability_and_hash_links(tmp_path: Path) -> None:
    ledger = _load_ledger()
    forecasts_dir = tmp_path / "archive" / "forecasts"
    race_code = "2026121306050411"

    with pytest.raises(FileNotFoundError, match="01_evaluation"):
        ledger.freeze_bets(race_code, {"marks": []}, forecasts_dir=forecasts_dir)

    eval_meta = ledger.freeze_evaluation(
        race_code,
        {"analysis_at": "2026-12-13T11:00:00+09:00", "independent_ranking": [{"rank": 1, "horse_number": 3}]},
        forecasts_dir=forecasts_dir,
    )
    eval_file = Path(eval_meta["path"])
    assert eval_file.exists()

    with pytest.raises(FileExistsError):
        ledger.freeze_evaluation(race_code, {"independent_ranking": []}, forecasts_dir=forecasts_dir)

    bets_meta = ledger.freeze_bets(
        race_code,
        {"objective": "expected_value", "bets": []},
        forecasts_dir=forecasts_dir,
    )
    assert bets_meta["evaluation_sha256"] == eval_meta["content_sha256"]

    with pytest.raises(FileExistsError):
        ledger.freeze_bets(race_code, {"objective": "hit_rate"}, forecasts_dir=forecasts_dir)

    rev_eval = ledger.freeze_evaluation(
        race_code,
        {"analysis_at": "2026-12-13T15:05:00+09:00", "independent_ranking": [{"rank": 1, "horse_number": 8}]},
        forecasts_dir=forecasts_dir,
        revision=1,
    )
    rev_data = json.loads(Path(rev_eval["path"]).read_text(encoding="utf-8"))
    assert rev_data["revision_of"] == eval_meta["content_sha256"]

    rev_bets = ledger.freeze_bets(
        race_code,
        {"objective": "expected_value", "bets": []},
        forecasts_dir=forecasts_dir,
        revision=1,
    )
    assert rev_bets["evaluation_sha256"] == rev_eval["content_sha256"]

    with pytest.raises(ValueError, match="error_categories"):
        ledger.record_review(race_code, {"error_categories": ["invalid_err"]}, forecasts_dir=forecasts_dir)

    review_meta = ledger.record_review(
        race_code,
        {
            "evaluation_scores": {
                "honmei_win": True,
                "winner_in_selected_top3": True,
                "selected_top3_in_actual_top3_count": 2,
                "settled_bets_available": True,
                "total_stake_yen": 1000,
                "total_payout_yen": 2400,
            },
            "error_categories": ["pace_error"],
            "candidate_hypotheses": [
                {
                    "knowledge_id": "test_hyp_1",
                    "title": "短縮ショック検証",
                    "status": "supported",
                }
            ],
        },
        forecasts_dir=forecasts_dir,
    )
    assert review_meta["evaluation_sha256"] == eval_meta["content_sha256"]
    assert review_meta["bets_sha256"] == bets_meta["content_sha256"]


def test_summarize_aggregates_multiple_races_and_promotion_candidates(tmp_path: Path) -> None:
    ledger = _load_ledger()
    forecasts_dir = tmp_path / "archive" / "forecasts"
    dates = ["20261101", "20261108", "20261115", "20261122", "20261129"]
    for idx, day in enumerate(dates):
        rc = f"{day}06050111"
        ledger.freeze_evaluation(rc, {"independent_ranking": []}, forecasts_dir=forecasts_dir)
        ledger.record_review(
            rc,
            {
                "evaluation_scores": {
                    "honmei_win": idx == 0,
                    "winner_in_selected_top3": idx < 2,
                    "selected_top3_in_actual_top3_count": 1 if idx < 3 else 0,
                    "settled_bets_available": True,
                    "total_stake_yen": 1000,
                    "total_payout_yen": 3200 if idx == 0 else 0,
                },
                "error_categories": ["condition_error"] if idx > 0 else [],
                "candidate_hypotheses": [
                    {
                        "knowledge_id": "repeat_hyp",
                        "title": "反復仮説",
                        "status": "supported",
                    }
                ],
            },
            forecasts_dir=forecasts_dir,
        )

    summary = ledger.summarize_reviews(forecasts_dir)
    assert summary["total_reviewed_races"] == 5
    assert summary["honmei_win_rate"] == 0.2
    assert summary["top3_pick_winner_rate"] == 0.4
    assert summary["avg_top3_pick_hits"] == 0.6
    assert summary["total_stake_yen"] == 5000
    assert summary["total_payout_yen"] == 3200
    assert summary["roi"] == 0.64
    assert summary["error_counts"] == {"condition_error": 4}
    assert len(summary["hypothesis_aggregates"]) == 1
    hyp = summary["hypothesis_aggregates"][0]
    assert hyp["supported_count"] == 5
    assert hyp["independent_days"] == 5
    assert hyp["promotion_candidate"] is True
