"""forecast_context圧縮、部分速度欠測診断、SQLゲートウェイ補足を検証する。"""

from __future__ import annotations

import asyncio
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest

from jvdata_bridge_mcp.sql_gateway import JvDataSqlGateway, JvDataUnsafeQueryError, _clean_relation_description
from jvdata_bridge_mcp.tools.misc import composite
from jvdata_bridge_mcp.tools.prediction import _speed_read_model, features
from jvdata_bridge_mcp.tools.race import condition_changes, forecast_context, opponent_class


def test_condition_changes_keep_none_for_unannounced_track_condition() -> None:
    """当日の馬場状態が未発表(None)のときchangedをTrueと偽らない。"""

    previous = condition_changes.RaceLastStart.model_construct(
        distance=1200,
        track="ダート・右",
        racecourse_name="東京",
        class_name="3勝",
        track_condition="良",
        race_date="2026-11-15",
        assigned_weight=57.0,
        jockey_name="戸崎 圭太",
    )
    row: dict[str, object] = {
        "current_distance": 1200,
        "current_track": "ダート・右",
        "current_racecourse_name": "中山",
        "current_track_condition": None,
        "current_class_name": "GIII",
        "current_assigned_weight": 57.0,
        "current_jockey_name": "戸崎圭太",
        "race_date": "2026-12-13",
    }
    changes = condition_changes._build_condition_changes(row, previous)
    assert changes.track_condition.changed is None
    assert changes.racecourse.changed is True
    assert changes.jockey_changed is False


def test_speed_read_model_reports_missing_horses_and_allows_partial_execution(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_fetch(_db: object, _sql: str, _params: dict[str, object], **_kw: object) -> list[dict[str, object]]:
        return [
            {
                "history_before_date": "2026-12-13",
                "track_code": "24",
                "venue_code": "06",
                "distance_meters": 1200,
                "target_horses": 16,
                "available_horses": 15,
                "missing_horses": [
                    {
                        "horse_number": 14,
                        "horse_id": "2023109999",
                        "horse_name": " ベスト　グリーン ",
                        "reason": "missing_speed_row",
                    }
                ],
            }
        ]

    monkeypatch.setattr(_speed_read_model, "fetch_rows", fake_fetch)
    status = asyncio.run(_speed_read_model.get_speed_quality_status(object(), "2026121306050411"))
    assert len(status.missing_horses) == 1
    assert status.missing_horses[0].horse_number == 14
    assert status.missing_horses[0].horse_name == "ベスト グリーン"
    with pytest.raises(ValueError, match="#14 ベスト グリーン"):
        asyncio.run(_speed_read_model.ensure_speed_quality_available(object(), "2026121306050411"))

    monkeypatch.setattr(features, "get_speed_quality_status", AsyncMock(return_value=status))
    monkeypatch.setattr(features, "fetch_rows", AsyncMock(return_value=[]))
    partial_feat = asyncio.run(
        features.build_get_horse_feature_matrix_tool(object())("2026121306050411", allow_partial_speed=True)
    )
    assert partial_feat.features == []

    monkeypatch.setattr(composite, "get_speed_quality_status", AsyncMock(return_value=status))
    monkeypatch.setattr(
        composite,
        "fetch_rows",
        AsyncMock(
            return_value=[
                {
                    "horse_number": 14,
                    "horse_id": "2023109999",
                    "horse_name": "ベストグリーン",
                    "jockey_id": "05798",
                    "trainer_id": "05798",
                    "historical_starts": 0,
                    "historical_top3": 0,
                    "history_reliability": 0.0,
                    "aptitude_score": 0.0,
                    "recent_form_score": 0.0,
                    "distance_aptitude_score": 0.0,
                    "course_aptitude_score": 0.0,
                    "closing_score": 0.0,
                    "time_quality_score": 0.0,
                    "speed_quality_score": None,
                    "speed_quality_coverage": None,
                    "speed_baseline_level": "unavailable",
                    "historical_market_score": 0.0,
                    "jockey_form_score": 0.5,
                    "trainer_form_score": 0.5,
                    "horse_jockey_form_score": 0.5,
                    "composite_score": None,
                    "market_free_composite_score": None,
                    "market_support_utility": 0.0,
                    "market_support_delta": None,
                    "indicator_version": "v3",
                    "market_free_model_version": "v3-mf",
                    "market_free_model_description": "desc",
                    "selected_race_code": "2026121306050411",
                }
            ]
        ),
    )
    comp_out = asyncio.run(
        composite.build_get_composite_analysis_tool(object())("2026121306050411", allow_partial_speed=True)
    )
    assert comp_out.unscored_horse_numbers == [14]
    assert comp_out.horses[0].speed_quality_score is None
    assert comp_out.horses[0].composite_score is None


def test_opponent_class_attaches_subsequent_wins_before_target() -> None:
    items = opponent_class._items_from_rows(
        [
            {
                "horse_number": 1,
                "horse_id": "h1",
                "horse_name": "H1",
                "run_number": 1,
                "past_race_code": "past01",
                "past_race_date": "2026-10-01",
                "past_race_name": "テスト特別",
                "class_name": "2勝クラス",
                "opponent_horse_id": "opp1",
                "opponent_horse_name": "相手1",
                "opponent_finish_position": 1,
                "opponent_time_difference_seconds": 0.0,
            }
        ],
        records={},
        subsequent_wins={"past01:opp1": 2},
    )
    assert items[0].top_three_opponents[0].subsequent_wins_before_target == 2


def test_compact_context_prunes_nulls_and_standard_segments() -> None:
    entries_out, facts, horses = forecast_context._prune_compact_context(
        [{"horse_number": 1, "apprentice_code": None}],
        {
            "jra-run:r1:h1": {
                "margin_code": "01",
                "margin_name": "クビ",
                "source_record_id": 123,
                "abnormality_code": None,
                "lap_segment_lengths_meters": [200, 200, 200],
            }
        },
        [{"horse_id": "h1", "horse_number": 1, "run_fact_ids": [], "current_conditions": {"track_condition": None}}],
        {"training": {"items": [{"horse_number": 1, "fitness_inference": None, "coverage": "boilerplate"}]}},
    )
    assert "apprentice_code" not in entries_out[0]
    assert "source_record_id" not in facts["jra-run:r1:h1"]
    assert "margin_code" not in facts["jra-run:r1:h1"]
    assert "lap_segment_lengths_meters" not in facts["jra-run:r1:h1"]
    assert "current_conditions" not in horses[0]
    assert "run_fact_ids" in horses[0]


def test_sql_gateway_fixes_mojibake_and_cross_schema_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    cleaned = _clean_relation_description("jv_mart", "weather_track", "??????: ??WE????????")
    assert "天候・馬場状態変更履歴" in cleaned

    class _EmptyRes:
        def mappings(self) -> "_EmptyRes":
            return self

        def scalars(self) -> "_EmptyRes":
            return self

        def all(self) -> list[object]:
            return []

    class _FakeConn:
        async def execute(self, *_args: object, **_kwargs: object) -> _EmptyRes:
            return _EmptyRes()

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def fake_conn(*_args: object, **_kwargs: object) -> object:
        yield _FakeConn()

    class _FakeDb:
        def read_connection(self, *_args: object, **_kwargs: object) -> object:
            return fake_conn()

    gateway = JvDataSqlGateway(cast(Any, _FakeDb()))
    monkeypatch.setattr(
        gateway,
        "list_tables",
        AsyncMock(return_value=[{"table_schema": "jv_data", "relation_name": "races", "description": ""}]),
    )
    with pytest.raises(JvDataUnsafeQueryError, match=r"available as jv_data\.races"):
        asyncio.run(gateway.table_schema("jv_mart.races"))
