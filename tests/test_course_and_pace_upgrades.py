"""コース系3ツールとペース系4ツールの再構築契約を検証する。"""

from __future__ import annotations

import asyncio
from datetime import datetime
from unittest.mock import AsyncMock

import pytest

from jvdata_bridge_mcp.tools import _observation_scope as obs_scope
from jvdata_bridge_mcp.tools import _race_boundary as boundary_mod
from jvdata_bridge_mcp.tools.course import advantage, distance_insight, frame_style_stats
from jvdata_bridge_mcp.tools.pace import beneficiaries, jockey_tactics, running_styles


def test_course_advantage_resolves_race_code_and_returns_breakdowns(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2026, 12, 13, 10, 0, tzinfo=obs_scope.JST)
    monkeypatch.setattr(boundary_mod, "now_jst", lambda: now)
    monkeypatch.setattr(
        boundary_mod,
        "fetch_rows",
        AsyncMock(return_value=[{"race_date": "2026-12-13", "scheduled_start_at": "2026-12-13T15:20:00"}]),
    )

    async def fake_fetch(_db: object, sql: str, _params: dict[str, object], **_kw: object) -> list[dict[str, object]]:
        if sql == advantage._TARGET_SQL:
            return [
                {
                    "venue_code": "06",
                    "venue_name": "中山競馬場",
                    "distance_meters": 1200,
                    "track_code": "24",
                    "track_name": "ダート・右",
                }
            ]
        return [
            {
                "section": "meta",
                "bucket_key": "meta",
                "venue_name": "中山競馬場",
                "track_name": "ダート・右",
                "race_count": 50,
                "starts": 780,
                "wins": 0,
                "top3_finishes": 0,
                "min_date": "2022-01-05",
                "max_date": "2026-12-12",
                "avg_finish": None,
                "avg_odds": None,
                "extra_a": 0,
                "extra_b": 0,
                "extra_c": 0,
                "extra_d": 0,
            },
            {
                "section": "frame_zone",
                "bucket_key": "outer_7_8",
                "starts": 200,
                "wins": 22,
                "top3_finishes": 56,
                "avg_finish": 7.1,
                "avg_odds": 28.4,
            },
            {
                "section": "style",
                "bucket_key": "front_runner",
                "starts": 60,
                "wins": 15,
                "top3_finishes": 27,
                "avg_finish": 4.2,
                "avg_odds": 12.1,
            },
            {
                "section": "corner4",
                "bucket_key": "lead_1_2",
                "starts": 100,
                "wins": 25,
                "top3_finishes": 48,
                "avg_finish": 4.0,
                "avg_odds": 10.5,
            },
            {
                "section": "ground",
                "bucket_key": "dry",
                "race_count": 40,
                "starts": 620,
                "wins": 200,
                "top3_finishes": 70,
                "extra_a": 300,
                "extra_b": 40,
                "extra_c": 150,
                "extra_d": 25,
            },
            {
                "section": "ground_outer",
                "bucket_key": "dry",
                "starts": 160,
                "wins": 44,
            },
        ]

    monkeypatch.setattr(advantage, "fetch_rows", fake_fetch)
    out = asyncio.run(advantage.build_course_advantage_analyzer_tool(object())(race_code="2026121306050411"))
    assert out.course is not None
    assert out.course.racecourse_code == "06"
    assert out.course.course_direction == "right"
    assert out.by_frame_zone[0].top3_rate == pytest.approx(56 / 200)
    assert out.by_running_style[0].key == "front_runner"
    assert out.by_fourth_corner_zone[0].key == "lead_1_2"
    assert out.ground_comparison["dry"].forward_top3_rate == pytest.approx(70 / 200)


def test_course_distance_insight_builds_pace_regimes_and_records(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2026, 12, 13, 10, 0, tzinfo=obs_scope.JST)
    monkeypatch.setattr(boundary_mod, "now_jst", lambda: now)
    monkeypatch.setattr(
        boundary_mod,
        "fetch_rows",
        AsyncMock(return_value=[{"race_date": "2026-12-13", "scheduled_start_at": "2026-12-13T15:20:00"}]),
    )

    async def fake_fetch(_db: object, sql: str, _params: dict[str, object], **_kw: object) -> list[dict[str, object]]:
        if sql == distance_insight._TARGET_SQL:
            return [
                {
                    "venue_code": "09",
                    "venue_name": "阪神競馬場",
                    "distance_meters": 1600,
                    "track_code": "18",
                    "track_name": "芝・右 外",
                }
            ]
        if sql == distance_insight._RECORD_SQL:
            return [
                {
                    "record_class": "course_record",
                    "record_type_name": "レコードタイム",
                    "record_time_seconds": 91.9,
                    "race_year": 2020,
                    "month_day": "0412",
                    "race_name": "桜花賞",
                    "grade_name": "G1",
                    "ground": "良",
                    "holder_horse_name": "テストレコード馬",
                }
            ]
        return [
            {
                "section": "summary",
                "bucket_key": "summary",
                "venue_name": "阪神競馬場",
                "track_name": "芝・右 外",
                "race_count": 40,
                "min_date": "2022-01-01",
                "max_date": "2026-12-12",
                "val_a": 35.1,
                "val_b": 34.4,
                "val_c": 15.2,
            },
            {
                "section": "pace",
                "bucket_key": "slow_pace",
                "race_count": 20,
                "val_a": 35.8,
                "val_b": 33.9,
                "val_c": 33.4,
                "count_a": 12,
                "count_b": 8,
                "count_c": 20,
            },
            {
                "section": "ground",
                "bucket_key": "良",
                "race_count": 30,
                "val_a": 93.4,
                "val_b": 93.3,
                "val_c": 92.8,
                "val_d": 33.8,
            },
        ]

    monkeypatch.setattr(distance_insight, "fetch_rows", fake_fetch)
    out = asyncio.run(distance_insight.build_course_distance_insight_tool(object())(race_code="2026121309050411"))
    assert out.course is not None and out.course.racecourse_name == "阪神競馬場"
    assert out.pace_regimes[0].winner_forward_rate == pytest.approx(0.6)
    assert out.benchmarks_by_ground[0].median_winning_time_seconds == pytest.approx(93.3)
    assert out.course_records[0].holder_horse_name == "テストレコード馬"


def test_frame_style_stats_adds_rates_filters_unknown_zero_and_adds_same_surface(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 13, 13, 0, tzinfo=obs_scope.JST)
    monkeypatch.setattr(boundary_mod, "now_jst", lambda: now)
    monkeypatch.setattr(
        boundary_mod,
        "fetch_rows",
        AsyncMock(return_value=[{"race_date": "2026-12-13", "scheduled_start_at": "2026-12-13T15:20:00"}]),
    )

    async def fake_fetch(_db: object, sql: str, _params: dict[str, object], **_kw: object) -> list[dict[str, object]]:
        if sql == frame_style_stats._TODAY_SURFACE_SQL:
            return [
                {
                    "race_codes": ["2026121306050401"],
                    "frame_number": 2,
                    "running_style_code": "2",
                    "running_style": "stalker",
                    "starts": 4,
                    "wins": 1,
                    "top3_finishes": 2,
                    "provisional_starts": 0,
                    "official_starts": 4,
                    "finish_position_count": 4,
                    "average_finish_position": 4.25,
                }
            ]
        return [
            {
                "cohort": "history",
                "first_race_date": "2022-01-05",
                "last_race_date": "2026-12-12",
                "race_codes": ["2026121206050310"],
                "frame_number": 1,
                "running_style_code": "0",
                "running_style": "unknown",
                "starts": 2,
                "wins": 0,
                "top3_finishes": 0,
                "provisional_starts": 0,
                "official_starts": 2,
                "finish_position_count": 0,
                "average_finish_position": None,
            },
            {
                "cohort": "history",
                "first_race_date": "2022-01-05",
                "last_race_date": "2026-12-12",
                "race_codes": ["2026121206050310"],
                "frame_number": 8,
                "running_style_code": "1",
                "running_style": "front_runner",
                "starts": 10,
                "wins": 2,
                "top3_finishes": 5,
                "provisional_starts": 0,
                "official_starts": 10,
                "finish_position_count": 10,
                "average_finish_position": 4.1,
            },
        ]

    monkeypatch.setattr(frame_style_stats, "fetch_rows", fake_fetch)
    out = asyncio.run(frame_style_stats.build_course_frame_style_stats_tool(object())("2026121306050411"))
    assert len(out.historical_stats) == 1
    assert out.historical_stats[0].win_rate == 0.2
    assert out.historical_stats[0].top3_rate == 0.5
    assert out.today_same_surface_race_count == 1
    assert out.today_same_surface_stats[0].top3_rate == 0.5


def test_pace_tools_standardize_horse_number_and_jockey_rates(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2026, 12, 13, 13, 0, tzinfo=obs_scope.JST)
    monkeypatch.setattr(obs_scope, "now_jst", lambda: now)

    monkeypatch.setattr(
        running_styles,
        "fetch_rows",
        AsyncMock(
            return_value=[
                {
                    "horse_number": 4,
                    "ketto_toroku_bango": "2022100004",
                    "horse_name": "サンプルホース",
                    "main_style": "front_runner",
                    "previous_style": "stalker",
                    "preferred_distance": "短距離",
                    "escape_count_last_5": 2,
                    "avg_fourth_corner_position": 2.4,
                    "avg_positions_gained": 0.5,
                    "style_stats": {
                        "front_runner": {
                            "starts": 2,
                            "wins": 1,
                            "seconds": 1,
                            "thirds": 0,
                            "win_rate": 0.5,
                            "top2_rate": 1.0,
                            "top3_rate": 1.0,
                        }
                    },
                }
            ]
        ),
    )
    rs_out = asyncio.run(running_styles.build_race_pace_running_styles_tool(object())("2026121306050411"))
    assert rs_out.items[0].horse_number == 4
    assert rs_out.items[0].escape_count_last_5 == 2
    assert rs_out.style_summary["front_runner"] == 1

    monkeypatch.setattr(
        beneficiaries,
        "fetch_rows",
        AsyncMock(
            return_value=[
                {
                    "race_code": "2026121306050411",
                    "race_name": "カペラステークス",
                    "horse_number": 4,
                    "horse_id": "2022100004",
                    "horse_name": "サンプルホース",
                    "jockey_id": "01170",
                    "jockey_name": "横山　武史",
                    "main_style": "front_runner",
                    "common_running_style": "front_runner",
                    "starts": 5,
                    "average_last_three_furlongs": 35.8,
                    "average_first_corner_position": 1.5,
                    "average_fourth_corner_position": 2.0,
                    "average_positions_gained": -0.5,
                    "position_deviation": 0.6,
                    "jockey_average_positions_gained": 0.2,
                    "jockey_position_stability": 0.72,
                }
            ]
        ),
    )
    ben_out = asyncio.run(beneficiaries.build_race_pace_identify_beneficiaries_tool(object())("2026121306050411"))
    assert ben_out.front_runners[0].horse_number == 4
    assert ben_out.front_runners[0].main_style == "front_runner"
    assert ben_out.positional_specialists[0].jockey_name == "横山武史"

    monkeypatch.setattr(
        jockey_tactics,
        "fetch_rows",
        AsyncMock(
            return_value=[
                {
                    "horse_number": 4,
                    "horse_name": "サンプルホース",
                    "jockey_code": "01170",
                    "jockey_name": "横山　武史",
                    "reference_starts": 50,
                    "forward_rides": 25,
                    "closing_rides": 20,
                    "forward_rate": 0.5,
                    "win_rate": 0.16,
                    "top3_rate": 0.4,
                    "average_first_corner_position": 5.2,
                    "average_finish_position": 4.9,
                }
            ]
        ),
    )
    jt_out = asyncio.run(jockey_tactics.build_race_pace_jockey_tactics_tool(object())("2026121306050411"))
    assert jt_out.tactics[0].horse_number == 4
    assert jt_out.tactics[0].jockey_name == "横山武史"
    assert jt_out.tactics[0].forward_rate == 0.5
