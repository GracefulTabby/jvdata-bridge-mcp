"""戦術分岐ツリー・ペース帯別診断・拡張ML特徴量・台帳集計の検証。"""

from __future__ import annotations

import asyncio
import importlib.util
import math
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jvdata_bridge_mcp.ml.expanded_features import (
    FEATURE_NAMES,
    FEATURE_VERSION,
    add_field_extensions,
    runner_extensions,
)
from jvdata_bridge_mcp.ml.research import extract as research_extract
from jvdata_bridge_mcp.tools import _observation_scope as obs_scope
from jvdata_bridge_mcp.tools.pace import beneficiaries
from jvdata_bridge_mcp.tools.prediction import probabilities, scenarios
from jvdata_bridge_mcp.tools.prediction._regime_diagnostics import (
    PaceRegimeDiagnostics,
    build_regime_diagnostics,
)
from jvdata_bridge_mcp.tools.prediction._tactical_tree import synthesize_tactical_scenario_tree
from jvdata_bridge_mcp.tools.prediction.positions import HorsePositionScenario, PositionScenarioUnavailable


def _horse_pos(
    horse_number: int,
    horse_name: str,
    *,
    early_rank: float,
    lead_prob: float,
    top3_prob: float,
    fourth_rank: float,
    makuri_rate: float | None = None,
    avg_advance: float | None = None,
) -> HorsePositionScenario:
    return HorsePositionScenario(
        horse_number=horse_number,
        horse_name=horse_name,
        history_races=8,
        history_coverage=0.4,
        jockey_history_rides=50,
        early_expected_rank=early_rank,
        early_lead_probability=lead_prob,
        early_top3_probability=top3_prob,
        early_position_band_probabilities={"lead": lead_prob, "forward": 0.3, "midfield": 0.2, "rear": 0.1},
        fourth_expected_rank=fourth_rank,
        fourth_lead_probability=0.1,
        fourth_top3_probability=0.3,
        fourth_position_band_probabilities={"lead": 0.1, "forward": 0.3, "midfield": 0.3, "rear": 0.3},
        historical_makuri_proxy_rate=makuri_rate,
        historical_average_advance=avg_advance,
    )


def test_tactical_tree_detects_pinched_inner_speed_turf_start_makuri_and_no_fake_probs() -> None:
    horses = [
        _horse_pos(1, "内逃馬", early_rank=1.8, lead_prob=0.32, top3_prob=0.72, fourth_rank=2.8),
        _horse_pos(4, "好位差馬", early_rank=5.5, lead_prob=0.05, top3_prob=0.18, fourth_rank=3.2),
        _horse_pos(6, "マクリ馬", early_rank=9.0, lead_prob=0.02, top3_prob=0.08, fourth_rank=4.0, makuri_rate=0.25),
        _horse_pos(8, "外先行馬", early_rank=2.0, lead_prob=0.29, top3_prob=0.70, fourth_rank=2.4),
    ]
    context = {
        "surface": "dirt",
        "is_turf_start_dirt": True,
        "course_baseline_rpci": 46.8,
        "course_baseline_lap_regime": "sustained_pace",
        "runners": {
            1: {"frame_number": 1, "surface_switched": True, "sprint_regime_starts": 2, "sprint_regime_top3": 1},
            4: {
                "frame_number": 4,
                "distance_delta_meters": -400,
                "sustained_regime_starts": 3,
                "sustained_regime_top3": 2,
                "historical_mean_pci": 46.5,
            },
            6: {"frame_number": 6, "sustained_regime_starts": 2, "sustained_regime_top3": 1},
            8: {"frame_number": 8, "sustained_regime_starts": 3, "sustained_regime_top3": 1},
        },
    }
    tree = synthesize_tactical_scenario_tree(
        horses, [{"pace_pressure_index": 0.45}], lead_uncertainty_index=0.82, context=context
    )
    assert tree.semantics == "deterministic_pre_race_tactical_hypotheses; branch_probabilities_not_estimated"
    assert tree.is_turf_start_dirt is True
    by_num = {g.horse_number: g for g in tree.gate_geometry}
    assert by_num[1].outside_faster_early_count >= 1
    assert "pinched_rail_leader" in by_num[1].tactical_tags
    assert "dirt_switch_inner_kickback_risk" in by_num[1].tactical_tags
    assert "outer_pressing_speed" in by_num[8].tactical_tags
    assert "turf_start_outer_advantage" in by_num[8].tactical_tags
    assert "shortening_400m_plus" in by_num[4].tactical_tags
    assert "makuri_capable" in by_num[6].tactical_tags
    branch_ids = [b.branch_id for b in tree.branches]
    assert branch_ids[:2] == ["contested_front_duel", "lone_lead_control"]
    assert "leaderless_tactical_shift" in branch_ids
    assert "outer_sweep_or_makuri" in branch_ids
    assert any("過小評価" in q or "砂被り" in q for q in tree.counterfactual_audit_questions)


def test_tactical_tree_recognizes_lone_unpressured_leader() -> None:
    horses = [
        _horse_pos(7, "単騎逃馬", early_rank=1.2, lead_prob=0.58, top3_prob=0.88, fourth_rank=1.4),
        _horse_pos(2, "差馬A", early_rank=6.0, lead_prob=0.08, top3_prob=0.22, fourth_rank=4.8),
        _horse_pos(4, "追込B", early_rank=9.0, lead_prob=0.03, top3_prob=0.10, fourth_rank=6.5),
    ]
    tree = synthesize_tactical_scenario_tree(
        horses,
        [{"pace_pressure_index": -0.6}],
        lead_uncertainty_index=0.45,
        context={"surface": "turf", "is_turf_start_dirt": False, "course_baseline_rpci": 52.4, "runners": {}},
    )
    by_num = {g.horse_number: g for g in tree.gate_geometry}
    assert "lone_speed_candidate" in by_num[7].tactical_tags
    assert tree.branches[0].branch_id == "lone_lead_control"
    assert tree.branches[0].branch_role == "primary_structural_hypothesis"


def test_simulate_race_scenarios_handles_tactical_tree_when_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_fetch_rows(*_args: object, **_kwargs: object) -> list[dict[str, object]]:
        return []

    async def unavailable(*_args: object, **_kwargs: object) -> tuple[object, ...]:
        raise PositionScenarioUnavailable("unsupported field")

    monkeypatch.setattr(scenarios, "fetch_rows", fake_fetch_rows)
    monkeypatch.setattr(scenarios, "forecast_position_scenarios", unavailable)
    result = asyncio.run(scenarios.build_simulate_race_scenarios_tool(object())("2026082307030212"))
    assert result.tactical_tree is None


def test_pace_beneficiaries_populates_regime_buckets_and_preserves_legacy_mocks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(obs_scope, "now_jst", lambda: datetime(2026, 12, 13, 10, 0, tzinfo=obs_scope.JST))
    monkeypatch.setattr(
        beneficiaries,
        "fetch_rows",
        AsyncMock(
            return_value=[
                {
                    "race_code": "2026121306050411",
                    "race_name": "サンプル特別",
                    "horse_number": 1,
                    "frame_number": 1,
                    "horse_id": "2022100001",
                    "horse_name": "内逃げ馬",
                    "jockey_id": "01170",
                    "jockey_name": "騎手A",
                    "main_style": "front_runner",
                    "common_running_style": "front_runner",
                    "starts": 5,
                    "average_last_three_furlongs": 35.8,
                    "average_first_corner_position": 1.2,
                    "average_fourth_corner_position": 1.8,
                    "average_positions_gained": -0.6,
                    "position_deviation": 0.4,
                    "average_pci": 52.8,
                    "sustained_pace_starts": 2,
                    "sustained_pace_top3": 0,
                    "closing_sprint_starts": 3,
                    "closing_sprint_top3": 2,
                    "distance_delta_meters": 0,
                    "course_baseline_rpci": 47.2,
                    "jockey_average_positions_gained": 0.1,
                    "jockey_position_stability": 0.72,
                },
                {
                    "race_code": "2026121306050411",
                    "race_name": "サンプル特別",
                    "horse_number": 5,
                    "frame_number": 5,
                    "horse_id": "2022100005",
                    "horse_name": "先行馬B",
                    "main_style": "stalker",
                    "common_running_style": "stalker",
                    "starts": 6,
                    "average_last_three_furlongs": 35.2,
                    "average_first_corner_position": 3.0,
                    "average_fourth_corner_position": 2.5,
                    "average_positions_gained": 0.5,
                    "average_pci": 49.0,
                    "sustained_pace_starts": 2,
                    "sustained_pace_top3": 1,
                    "closing_sprint_starts": 2,
                    "closing_sprint_top3": 1,
                    "distance_delta_meters": 200,
                    "course_baseline_rpci": 47.2,
                },
                {
                    "race_code": "2026121306050411",
                    "race_name": "サンプル特別",
                    "horse_number": 9,
                    "frame_number": 8,
                    "horse_id": "2022100009",
                    "horse_name": "短縮差し馬",
                    "main_style": "closer",
                    "common_running_style": "closer",
                    "starts": 7,
                    "average_last_three_furlongs": 34.1,
                    "average_first_corner_position": 10.0,
                    "average_fourth_corner_position": 6.5,
                    "average_positions_gained": 3.5,
                    "average_pci": 46.2,
                    "sustained_pace_starts": 4,
                    "sustained_pace_top3": 3,
                    "closing_sprint_starts": 2,
                    "closing_sprint_top3": 0,
                    "distance_delta_meters": -400,
                    "course_baseline_rpci": 47.2,
                },
            ]
        ),
    )
    out = asyncio.run(beneficiaries.build_race_pace_identify_beneficiaries_tool(object())("2026121306050411"))
    assert out.course_baseline_rpci == 47.2
    assert out.course_lap_regime == "sustained_pace"
    assert out.sustained_pace_beneficiaries[0].horse_number == 9
    assert "shortening_400m_plus" in out.sustained_pace_beneficiaries[0].tactical_fit_tags
    assert out.closing_sprint_beneficiaries[0].horse_number == 1
    assert any(r.horse_number == 1 for r in out.front_pressure_risks)


def test_expanded_ml_features_cover_99_features_without_leakage_and_handle_gate_omission() -> None:
    assert FEATURE_VERSION == "prior-date-market-free-v2"
    assert len(FEATURE_NAMES) == 99
    assert "lap_400_200_seconds" in research_extract.EXTRACTS["training"]

    card = {"race_date": "2040-03-01", "track_code": "23", "distance_meters": 1400, "official_class_rank": 40}
    history = [
        {
            "race_date": "2040-02-01",
            "is_final_result": True,
            "is_complete_result": True,
            "is_starter": True,
            "is_finisher": True,
            "official_class_rank": 30,
            "distance_meters": 1800,
            "track_code": "23",
            "finish_position": 1,
            "time_difference_seconds": -0.4,
            "elapsed_seconds": 112.0,
            "last_three_furlongs_seconds": 37.0,
            "closing_quality": 0.9,
            "closing_residual": 0.5,
            "clock_residual": 0.8,
            "clock_reference_count": 100.0,
            "opponent_strength": 0.6,
            "historical_pace_z": 0.7,
        }
    ]
    training = [
        {
            "training_date": "2040-02-26",
            "training_type": "slope",
            "quality_status": "valid",
            "four_furlongs_seconds": 53.0,
            "lap_400_200_seconds": 12.5,
            "lap_200_0_seconds": 12.1,
            "normalized_4f": 0.8,
            "normalized_last1f": 1.1,
        },
        {
            "training_date": "2040-02-24",
            "training_type": "woodchip",
            "quality_status": "valid",
            "four_furlongs_seconds": 52.0,
            "lap_400_200_seconds": 12.2,
            "lap_200_0_seconds": 11.6,
            "normalized_4f": 1.0,
            "normalized_last1f": 1.4,
        },
    ]
    ext = runner_extensions(card, history, training)
    assert ext["shortening_shock_400m"] == 1.0
    assert ext["close_defeat_rebound"] == 0.0
    assert ext["dominant_prior_win_class_up"] == 1.0
    assert math.isfinite(ext["runner_pci_mean"])
    assert ext["closing_top_rank_rate"] == 1.0
    assert ext["training_breeze_count"] == 2.0
    assert ext["training_sharp_breeze_count"] == 2.0
    assert ext["training_facility_combo"] == 1.0

    rows_with_gate = [
        dict(
            gate=0.1,
            early_lead_rate=0.5,
            early_top3_rate=0.7,
            early_frontness=0.7,
            high_pace_quality=0.5,
            slow_pace_quality=0.6,
            clock_residual_mean=0.2,
        ),
        dict(
            gate=0.9,
            early_lead_rate=0.4,
            early_top3_rate=0.6,
            early_frontness=0.6,
            high_pace_quality=0.6,
            slow_pace_quality=0.5,
            clock_residual_mean=0.1,
        ),
    ]
    add_field_extensions(rows_with_gate)
    assert rows_with_gate[0]["inside_lead_pressure"] == pytest.approx(0.0)
    assert rows_with_gate[0]["outside_lead_pressure"] == pytest.approx(0.4)
    assert rows_with_gate[0]["pinched_inner_front_risk"] > 0.0
    assert rows_with_gate[0]["lone_lead_advantage"] < 0.5


def test_regime_diagnostics_shrinkage_and_probabilities_attachment(monkeypatch: pytest.MonkeyPatch) -> None:
    runs = [
        {
            "distance_meters": 1600,
            "track_code": "11",
            "elapsed_seconds": 93.1,
            "last_three_furlongs_seconds": 36.6,
            "starters": 16,
            "finish_position": 1,
            "race_laps": [12.0, 10.7, 11.1, 11.3, 11.4, 11.9, 12.2, 12.5],
        },
        {
            "distance_meters": 1600,
            "track_code": "11",
            "elapsed_seconds": 94.0,
            "last_three_furlongs_seconds": 36.9,
            "starters": 16,
            "finish_position": 2,
            "race_laps": [12.1, 10.8, 11.2, 11.5, 11.5, 12.0, 12.3, 12.6],
        },
        {
            "distance_meters": 1600,
            "track_code": "11",
            "elapsed_seconds": 96.2,
            "last_three_furlongs_seconds": 33.4,
            "starters": 16,
            "finish_position": 10,
            "race_laps": [13.0, 12.2, 12.6, 12.5, 12.5, 11.2, 11.0, 11.2],
        },
    ]
    diag = build_regime_diagnostics(runs)
    assert diag.sustained_pace_starts == 2
    assert diag.closing_sprint_starts == 1
    assert diag.sustained_pace_quality is not None and diag.closing_sprint_quality is not None
    assert diag.sustained_pace_quality > diag.closing_sprint_quality
    assert diag.regime_tilt_direction == "sustained_pace_leaning"

    from jvdata_bridge_mcp.ml import live

    sample_diag = PaceRegimeDiagnostics(
        historical_mean_pci=47.0,
        sustained_pace_starts=3,
        sustained_pace_quality=0.72,
        closing_sprint_starts=1,
        closing_sprint_quality=0.45,
        regime_tilt_direction="sustained_pace_leaning",
    )

    class _FakeDb:
        read_connection = object()

    prov = SimpleNamespace(model_dump=lambda: {})
    monkeypatch.setattr(probabilities, "load_active_model", lambda: None)
    monkeypatch.setattr(
        live,
        "current_roster",
        AsyncMock(return_value=([{"horse_number": 1}, {"horse_number": 2}], prov, prov)),
    )
    monkeypatch.setattr(probabilities, "ensure_speed_quality_available", AsyncMock())
    monkeypatch.setattr(
        probabilities,
        "fetch_rows",
        AsyncMock(
            return_value=[
                {
                    "race_code": "2040061005010111",
                    "horse_number": n,
                    "horse_id": f"h{n}",
                    "starts": 3,
                    "history_reliability": 0.4,
                    "speed_quality_coverage": 1.0,
                    "aptitude_score": 0.5,
                    "recent_form_score": 0.5,
                    "distance_aptitude_score": 0.5,
                    "course_aptitude_score": 0.5,
                    "closing_score": 0.5,
                    "time_quality_score": 0.5,
                    "speed_quality_score": 0.5,
                    "jockey_form_score": 0.5,
                    "trainer_form_score": 0.5,
                    "horse_jockey_form_score": 0.5,
                    "historical_market_score": 0.5,
                    "raw_score": 1.0,
                    "win_probability": 0.5,
                    "market_free_model_version": "diag",
                    "market_free_model_description": "diag",
                    "market_free_raw_score": 1.0,
                    "market_free_utility": 0.0,
                    "market_free_probability": 0.5,
                    "market_support_utility": 0.0,
                }
                for n in (1, 2)
            ]
        ),
    )
    monkeypatch.setattr(probabilities, "fetch_pace_regime_diagnostics", AsyncMock(return_value={"h1": sample_diag}))
    out = asyncio.run(probabilities.build_predict_race_probabilities_tool(_FakeDb())("2040061005010111"))
    assert sum(item.win_probability for item in out.probabilities) == pytest.approx(1.0)
    by_id = {item.horse_id: item for item in out.probabilities}
    assert by_id["h1"].pace_regime_diagnostics == sample_diag
    assert by_id["h2"].pace_regime_diagnostics is None


def test_ledger_summarize_counts_realized_tactical_branch_roles(tmp_path: Path) -> None:
    script_path = (
        Path(__file__).resolve().parent.parent
        / ".agents"
        / "skills"
        / "jra-race-forecast"
        / "scripts"
        / "forecast_ledger.py"
    )
    spec = importlib.util.spec_from_file_location("forecast_ledger_upgrade_test", script_path)
    assert spec is not None and spec.loader is not None
    ledger = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = ledger
    spec.loader.exec_module(ledger)

    forecasts_dir = tmp_path / "archive" / "forecasts"
    rc1 = "2026110106050111"
    ledger.freeze_evaluation(rc1, {"independent_ranking": []}, forecasts_dir=forecasts_dir)
    ledger.record_review(
        rc1,
        {
            "actual_outcome": {"realized_branch_role": "counter_structural_hypothesis"},
            "evaluation_scores": {"honmei_win": True, "winner_in_selected_top3": True},
        },
        forecasts_dir=forecasts_dir,
    )
    summary = ledger.summarize_reviews(forecasts_dir)
    assert summary["tactical_branch_outcomes"] == {"counter_structural_hypothesis": 1}
