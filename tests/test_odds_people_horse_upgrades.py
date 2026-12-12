"""オッズ、競走馬、騎手、調教師ツールの高速化・精度向上仕様を検証する。"""

from __future__ import annotations

import asyncio
from datetime import datetime
from unittest.mock import AsyncMock

import pytest

from jvdata_bridge_mcp.tools import _observation_scope as obs_scope
from jvdata_bridge_mcp.tools import _race_boundary as boundary_mod
from jvdata_bridge_mcp.tools.horse import compare as horse_compare
from jvdata_bridge_mcp.tools.jockey import recent_form as jockey_recent_form
from jvdata_bridge_mcp.tools.odds import table as odds_table
from jvdata_bridge_mcp.tools.trainer import compare as trainer_compare
from jvdata_bridge_mcp.tools.trainer import distance_specialty
from jvdata_bridge_mcp.tools.trainer import performance as trainer_performance


def test_odds_table_prunes_by_source_record_type_and_computes_win_shares(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(obs_scope, "now_jst", lambda: datetime(2026, 12, 13, 14, 0, tzinfo=obs_scope.JST))
    captured: dict[str, object] = {}

    async def fake_fetch(_db: object, sql: str, params: dict[str, object], **_kw: object) -> list[dict[str, object]]:
        assert "source_record_type=:source_record_type" in sql
        captured.update(params)
        return [
            {
                "combination": "01",
                "horse_number_1": 1,
                "odds": 2.0,
                "odds_status": "available",
                "popularity": 1,
                "horse_name": "  ホープ　一号 ",
                "snapshot_at": "2026-12-13T13:55:00",
                "data_stage_code": "1",
                "source_artifact_hash": "abc",
                "snapshot_row_count": 2,
                "matching_row_count": 2,
                "expected_horse_numbers": [1, 2],
                "observed_horse_numbers": [1, 2],
                "card_name_pairs": ["1:ホープ 一号", "2:テスト二号"],
            },
            {
                "combination": "02",
                "horse_number_1": 2,
                "odds": 4.0,
                "odds_status": "available",
                "popularity": 2,
                "horse_name": "テスト二号",
                "snapshot_at": "2026-12-13T13:55:00",
                "data_stage_code": "1",
                "source_artifact_hash": "abc",
                "snapshot_row_count": 2,
                "matching_row_count": 2,
                "expected_horse_numbers": [1, 2],
                "observed_horse_numbers": [1, 2],
                "card_name_pairs": ["1:ホープ 一号", "2:テスト二号"],
            },
        ]

    monkeypatch.setattr(odds_table, "fetch_rows", fake_fetch)
    out = asyncio.run(odds_table.build_odds_table_tool(object())("2026121306050411", "win"))
    assert captured["source_record_type"] == "O1"
    assert out.overround == pytest.approx(0.75)
    assert out.items[0].horse_name == "ホープ 一号"
    assert out.items[0].market_win_share == pytest.approx(0.6667)
    assert out.items[1].market_win_share == pytest.approx(0.3333)


def test_odds_table_attaches_horse_names_for_multi_horse_bets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(obs_scope, "now_jst", lambda: datetime(2026, 12, 13, 14, 0, tzinfo=obs_scope.JST))
    monkeypatch.setattr(
        odds_table,
        "fetch_rows",
        AsyncMock(
            return_value=[
                {
                    "combination": "0102",
                    "horse_number_1": 1,
                    "horse_number_2": 2,
                    "odds": 5.4,
                    "odds_status": "available",
                    "popularity": 1,
                    "snapshot_at": "2026-12-13T13:55:00",
                    "data_stage_code": "1",
                    "source_artifact_hash": "abc",
                    "snapshot_row_count": 1,
                    "matching_row_count": 1,
                    "expected_horse_numbers": [1, 2],
                    "observed_horse_numbers": [1],
                    "card_name_pairs": ["1:ホープ一号", "2:テスト二号"],
                }
            ]
        ),
    )
    out = asyncio.run(odds_table.build_odds_table_tool(object())("2026121306050411", "quinella"))
    assert out.items[0].horse_names == ["ホープ一号", "テスト二号"]
    assert out.overround is None


def test_compare_horses_supports_list_and_boundary_stats(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2026, 12, 13, 10, 0, tzinfo=obs_scope.JST)
    monkeypatch.setattr(boundary_mod, "now_jst", lambda: now)
    monkeypatch.setattr(
        boundary_mod,
        "fetch_rows",
        AsyncMock(return_value=[{"race_date": "2026-12-13", "scheduled_start_at": "2026-12-13T15:20:00"}]),
    )

    async def fake_fetch(_db: object, sql: str, _params: dict[str, object], **_kw: object) -> list[dict[str, object]]:
        if sql == horse_compare._SQL:
            return [
                {
                    "horse_id": "2022100001",
                    "horse_name": "テストホース",
                    "sire_name": "ロードカナロア",
                    "dam_sire_name": "ディープインパクト",
                    "trainer_name": "藤岡　健一",
                }
            ]
        return [{"horse_id": "2022100001", "starts": 10, "wins": 3, "top3_finishes": 6}]

    monkeypatch.setattr(horse_compare, "fetch_rows", fake_fetch)
    out = asyncio.run(horse_compare.build_compare_horses_tool(object())(["2022100001"], race_code="2026121306050411"))
    assert out.horses[0].trainer_name == "藤岡健一"
    assert out.horses[0].win_rate == 0.3
    assert out.horses[0].top3_rate == 0.6


def test_jockey_recent_form_computes_summary_and_pushes_lookback(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[dict[str, object]] = []

    async def fake_fetch(_db: object, sql: str, params: dict[str, object], **_kw: object) -> list[dict[str, object]]:
        captured.append(dict(params))
        assert "jv_mart.race_cards" in sql
        return [
            {
                "jockey_code": "01170",
                "jockey_name": "横山　武史",
                "race_id": "2026121206050311",
                "race_date": "2026-12-12",
                "racecourse_code": "06",
                "racecourse_name": "中山競馬場",
                "race_name": "ステークス",
                "distance_meters": 1200,
                "track_name": "ダート・右",
                "horse_id": "h1",
                "horse_name": "ウマ1",
                "finish_position": 1,
                "running_style_code": "2",
                "running_style": "stalker",
            },
            {
                "jockey_code": "01170",
                "jockey_name": "横山　武史",
                "race_id": "2026121206050310",
                "race_date": "2026-12-12",
                "racecourse_code": "06",
                "racecourse_name": "中山競馬場",
                "race_name": "テスト戦",
                "distance_meters": 1600,
                "track_name": "芝・右",
                "horse_id": "h2",
                "horse_name": "ウマ2",
                "finish_position": 5,
                "running_style_code": "3",
                "running_style": "closer",
            },
        ]

    monkeypatch.setattr(jockey_recent_form, "fetch_rows", fake_fetch)
    out = asyncio.run(jockey_recent_form.build_jockey_recent_form_tool(object())("01170", "2026121306050411", limit=2))
    assert captured[0]["lookback_days"] == 365
    assert out.summary.starts == 2
    assert out.summary.win_rate == 0.5
    assert out.form[0].jockey_name == "横山武史"


def test_trainer_tools_handle_invited_trainers_and_exact_mile_band(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2026, 12, 13, 10, 0, tzinfo=obs_scope.JST)
    monkeypatch.setattr(boundary_mod, "now_jst", lambda: now)
    monkeypatch.setattr(
        boundary_mod,
        "fetch_rows",
        AsyncMock(return_value=[{"race_date": "2026-12-13", "scheduled_start_at": "2026-12-13T15:20:00"}]),
    )

    async def fake_perf_fetch(
        _db: object, sql: str, _params: dict[str, object], **_kw: object
    ) -> list[dict[str, object]]:
        if sql == trainer_performance._CARD_NAME_SQL:
            return [{"trainer_name": "坂井　英光"}]
        return []

    monkeypatch.setattr(trainer_performance, "fetch_rows", fake_perf_fetch)
    perf_out = asyncio.run(trainer_performance.build_analyze_trainer_performance_tool(object())("05798"))
    assert perf_out.performances[0].trainer_name == "坂井英光"
    assert perf_out.performances[0].note is not None

    monkeypatch.setattr(
        trainer_compare,
        "fetch_rows",
        AsyncMock(
            return_value=[
                {
                    "trainer_code": "05798",
                    "trainer_name": "坂井　英光",
                    "affiliation_name": None,
                    "horse_numbers": [14],
                    "starts": 0,
                    "wins": 0,
                    "top3_finishes": 0,
                    "recent_1y_starts": 0,
                    "recent_1y_top3": 0,
                    "earned_prize_money_yen": None,
                }
            ]
        ),
    )
    cmp_out = asyncio.run(trainer_compare.build_compare_race_trainers_tool(object())("2026121306050411"))
    assert cmp_out.trainers[0].horse_numbers == [14]
    assert cmp_out.trainers[0].trainer_name == "坂井英光"

    monkeypatch.setattr(
        distance_specialty,
        "fetch_rows",
        AsyncMock(
            return_value=[
                {
                    "trainer_code": "01001",
                    "trainer_name": "国枝　栄",
                    "distance_category": "マイル",
                    "track_type": "turf",
                    "provisional_starts": 0,
                    "starts": 40,
                    "wins": 8,
                    "top3_finishes": 16,
                    "flat_prize_money_yen": 100_000_000,
                }
            ]
        ),
    )
    ds_out = asyncio.run(
        distance_specialty.build_analyze_trainer_distance_specialty_tool(object())("マイル", "芝", "01001")
    )
    assert ds_out.specialties[0].distance_band_code == "turf_1401_1800"
    assert ds_out.specialties[0].win_rate == 0.2
    assert ds_out.specialties[0].top3_rate == 0.4
