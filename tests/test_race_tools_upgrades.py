"""Phase 2で改善したレース検索・概要・出馬表・結果・証拠・類似レースの契約検証。"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from jvdata_bridge_mcp.tools.race import entries, evidence, graded, results, search, similar, summary, track_condition


def test_search_races_exposes_truncation_and_jra_class(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_fetch_rows(
        _db: object, sql: str, params: dict[str, object], **_kw: object
    ) -> list[dict[str, object]]:
        assert params["fetch_limit"] == 3
        assert "matched_races AS MATERIALIZED" in sql
        return [
            {
                "race_code": "2026121306050401",
                "race_date": "2026-12-13",
                "year": 2026,
                "racecourse_code": "06",
                "racecourse_name": "中山競馬場",
                "race_number": 1,
                "race_name": None,
                "race_condition_name": "未勝利",
                "class_name": "未勝利",
                "age_condition_name": "サラブレッド系2歳",
                "weight_type_name": "馬齢",
                "is_female_only": False,
                "grade_code": "",
                "distance": 1200,
                "track_code": "24",
                "track_name": "平地　ダート 右回り",
                "course_division": "A",
            }
            for _ in range(3)
        ]

    monkeypatch.setattr(search, "fetch_rows", fake_fetch_rows)
    out = asyncio.run(search.build_search_races_tool(object())(limit=2, race_date="2026-12-13"))
    assert out.returned_count == 2
    assert out.truncated is True
    assert out.races[0].class_name == "未勝利"
    assert out.races[0].track_name == "平地 ダート 右回り"


def test_graded_races_exposes_truncation_and_weight_type(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        graded,
        "fetch_rows",
        AsyncMock(
            return_value=[
                {
                    "race_code": "2026121309050411",
                    "race_name": "阪神ジュベナイルフィリーズ",
                    "age_condition_name": "サラブレッド系2歳",
                    "weight_type_name": "馬齢",
                    "is_female_only": True,
                    "track_name": "平地　芝 　　右回り 外回り",
                    "course_division": "B ",
                }
            ]
        ),
    )
    out = asyncio.run(graded.build_get_graded_races_tool(object())(grade="G1"))
    assert out.returned_count == 1
    assert out.truncated is False
    assert out.races[0].is_female_only is True
    assert out.races[0].weight_type_name == "馬齢"
    assert out.races[0].track_name == "平地 芝 右回り 外回り"
    assert out.races[0].course_division == "B"


def test_race_summary_includes_race_number_class_and_course_parts() -> None:
    row = {
        "race_code": "2026121309050411",
        "race_number": 11,
        "race_name": "阪神ジュベナイルフィリーズ",
        "race_subtitle": "",
        "race_date": "2026-12-13",
        "scheduled_start_at": "2026-12-13T15:40:00",
        "racecourse_code": "09",
        "racecourse_name": "阪神競馬場",
        "class_name": "オープン",
        "age_condition_name": "サラブレッド系2歳",
        "weight_type_name": "馬齢",
        "is_female_only": True,
        "distance": 1600,
        "track_type": "平地　芝 　　右回り 外回り",
        "track_code": "18",
        "course_division": "B",
        "declared_entry_count": 18,
        "starter_count": None,
        "grade_code": "A",
        "grade_name": "G1（平地競走）",
    }
    out = summary._output_from_row(row)
    assert out.race_number == 11
    assert out.class_name == "オープン"
    assert out.is_female_only is True
    assert out.surface == "turf"
    assert out.course_direction == "right"
    assert out.course_layout == "outer"
    assert out.track_type == "平地 芝 右回り 外回り"


def test_entries_list_decodes_apprentice_reduction_and_cleans_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        entries,
        "fetch_rows",
        AsyncMock(
            return_value=[
                {
                    "race_code": "2026121306050401",
                    "horse_number": 1,
                    "horse_id": "2024100001",
                    "horse_name": "テストホース",
                    "jockey_name": "小林　美駒",
                    "trainer_name": "松永　康利",
                    "owner_name": "テスト　オーナー",
                    "affiliation_name": "美浦 ",
                    "apprentice_code": "2",
                    "assigned_weight_kg": 53.0,
                }
            ]
        ),
    )
    out = asyncio.run(entries.build_entries_list_tool(object())("2026121306050401"))
    assert out.entries[0].jockey_name == "小林美駒"
    assert out.entries[0].apprentice_code == "2"
    assert out.entries[0].apprentice_weight_reduction_kg == 2.0


def test_track_condition_cleans_sentinels_and_picks_target_surface(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        track_condition,
        "fetch_rows",
        AsyncMock(
            return_value=[
                {
                    "race_code": "2026121306050411",
                    "target_race_date": "2026-12-13",
                    "racecourse_code": "06",
                    "racecourse_name": "中山競馬場",
                    "track_code": "24",
                    "track_name": "平地　ダート 右回り",
                    "observation_date": "2026-12-13",
                    "announced_at": "2026-12-13T00:05:00",
                    "current_weather_code": "1",
                    "current_weather_name": "晴",
                    "current_turf_condition_code": "0",
                    "current_turf_condition_name": "未設定・未整備時の初期値(主に地方競馬)",
                    "current_dirt_condition_code": "2",
                    "current_dirt_condition_name": "稍重",
                }
            ]
        ),
    )
    monkeypatch.setattr(
        track_condition,
        "observation_parameters",
        lambda _rc: {
            "race_code": "2026121306050411",
            "today": "2026-12-13",
            "target_race_date": "2026-12-13",
            "analysis_at": "2026-12-13T09:00:00+09:00",
            "analysis_local": "2026-12-13T09:00:00",
        },
    )
    out = asyncio.run(track_condition.build_track_condition_summary_tool(object())("2026121306050411"))
    cond = out.conditions[0]
    assert cond.target_surface == "dirt"
    assert cond.target_condition_name == "稍重"
    assert cond.turf_condition_name is None


def test_results_and_evidence_include_payouts(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_results_fetch(
        _db: object, sql: str, _params: dict[str, object], **_kw: object
    ) -> list[dict[str, object]]:
        if "FROM jv_mart.payouts" in sql:
            return [
                {"bet_type": "win", "combination": "05", "payout_amount_yen": 450, "popularity": 2, "is_refund": False}
            ]
        return [
            {
                "race_code": "2026121206050310",
                "race_date": "2026-12-12",
                "horse_number": 5,
                "horse_name": "モーゲンセン",
                "jockey_name": "戸崎　圭太",
                "finish_position": 1,
                "abnormality_code": "0",
                "abnormality_name": "下記以外　または未設定・未整備時の初期値",
                "is_final_result": True,
                "is_complete_result": True,
                "is_starter": True,
                "is_finisher": True,
                "margin_name": "クビ",
            }
        ]

    monkeypatch.setattr(results, "fetch_rows", fake_results_fetch)
    res = asyncio.run(results.build_get_race_results_tool(object())(race_code="2026121206050310"))
    assert res.results[0].jockey_name == "戸崎圭太"
    assert res.results[0].abnormality_name is None
    assert len(res.payouts) == 1
    assert res.payouts[0].payout_amount_yen == 450

    async def fake_evidence_fetch(
        _db: object, sql: str, _params: dict[str, object], **_kw: object
    ) -> list[dict[str, object]]:
        if "FROM jv_mart.payouts" in sql:
            return [
                {"bet_type": "win", "combination": "05", "payout_amount_yen": 450, "popularity": 2, "is_refund": False}
            ]
        return [
            {
                "race_code": "2026121206050310",
                "race_name": "アクアラインS",
                "track_code": "24",
                "distance": 1200,
                "front_3f": 32.8,
                "back_3f": 36.2,
                "lap_times": [11.7, 10.2, 10.9, 11.7, 11.8, 12.7],
                "horse_number": 5,
                "horse_name": "モーゲンセン",
                "finish_position": 1,
                "elapsed_seconds": 69.0,
                "time_difference_seconds": 0.0,
                "is_final_result": True,
                "is_complete_result": True,
                "is_starter": True,
                "is_finisher": True,
                "abnormality_code": "0",
            }
        ]

    monkeypatch.setattr(evidence, "fetch_rows", fake_evidence_fetch)
    ev = asyncio.run(evidence.build_race_evidence_collector_tool(object())("2026121206050310"))
    assert ev.items[0].horse_number == 5
    assert ev.laps is not None
    assert ev.laps.pace_regime == "high"
    assert ev.laps.pace_diff_3f_seconds == -3.4
    assert len(ev.payouts) == 1


def test_similar_races_summary_and_class_filter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        similar,
        "fetch_rows",
        AsyncMock(
            return_value=[
                {
                    "race_code": "2025121406050411",
                    "track_code": "24",
                    "track_name": "平地　ダート 右回り",
                    "weather_name": "曇",
                    "turf_condition_name": "未設定・未整備時の初期値",
                    "dirt_condition_name": "稍重",
                    "front_3f": 33.1,
                    "back_3f": 35.5,
                    "winning_time_seconds": 68.6,
                    "winner_frame_number": 5,
                    "winner_running_style": "stalker",
                }
            ]
        ),
    )
    out = asyncio.run(similar.build_analyze_similar_races_tool(object())("2026121306050411"))
    assert out.races[0].turf_condition_name is None
    assert out.races[0].track_condition_name == "稍重"
    assert out.summary.matched_count == 1
    assert out.summary.average_winning_seconds == 68.6
    assert out.summary.winner_style_counts == {"stalker": 1}
    assert out.summary.winner_frame_zone_counts == {"middle_3_6": 1}
