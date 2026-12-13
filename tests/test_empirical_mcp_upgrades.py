"""接続同時実行制御・調教評価・部分速度確率・合成オッズ・SQL統計関数の契約試験。"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import date, datetime
from typing import AsyncIterator

import pytest

from jvdata_bridge_mcp.config import JvDataSettings
from jvdata_bridge_mcp.database import JvDataDatabase
from jvdata_bridge_mcp.sql_gateway import JvDataUnsafeQueryError, validate_custom_select
from jvdata_bridge_mcp.tools import _observation_scope as obs_scope
from jvdata_bridge_mcp.tools import _runtime
from jvdata_bridge_mcp.tools._race_boundary import RaceBoundary
from jvdata_bridge_mcp.tools.odds import table as odds_table
from jvdata_bridge_mcp.tools.prediction import probabilities
from jvdata_bridge_mcp.tools.prediction._speed_read_model import SpeedQualityStatus
from jvdata_bridge_mcp.tools.race import condition_changes, entries, recent_form
from jvdata_bridge_mcp.tools.race._entry_changes import CurrentEntryObservations
from jvdata_bridge_mcp.tools.training import _normalization as training_norm
from jvdata_bridge_mcp.tools.training import condition_summary, evaluation

ALLOWED_SCHEMAS: frozenset[str] = frozenset({"jv_data", "jv_mart", "jv_ref"})
RACE_CODE = "2026121306050411"


def test_database_connection_semaphore_bounds_concurrency() -> None:
    """接続プール上限に合わせて同時read_connection数を制限し、disposeで解放する。"""

    settings = JvDataSettings(database_url="postgresql://reader@invalid/jvdata", pool_size=1, max_overflow=1)
    database = JvDataDatabase(settings)

    active = 0
    peak = 0

    class FakeConnection:
        async def execute(self, *_args: object, **_kwargs: object) -> None:
            return None

    class FakeEngine:
        @asynccontextmanager
        async def begin(self) -> AsyncIterator[FakeConnection]:
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            try:
                await asyncio.sleep(0.02)
                yield FakeConnection()
            finally:
                active -= 1

        async def dispose(self) -> None:
            return None

    database._engine = FakeEngine()  # type: ignore[assignment]

    async def exercise() -> None:
        async def acquire_once() -> None:
            async with database.read_connection():
                await asyncio.sleep(0.01)

        await asyncio.gather(*(acquire_once() for _ in range(6)))
        assert peak == 2
        assert len(database._semaphores) == 1
        await database.dispose()
        assert len(database._semaphores) == 0

    asyncio.run(exercise())


def test_forecast_read_session_is_reentrant_and_shares_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """ネストしたforecast_read_sessionは外側のセッションとキャッシュを再利用する。"""

    calls: list[str] = []

    async def fake_db_read(
        _database: object,
        sql: str,
        _payload: dict[str, object],
        **_kwargs: object,
    ) -> list[dict[str, object]]:
        calls.append(sql)
        return [{"value": 1}]

    monkeypatch.setattr(_runtime, "_fetch_db_rows", fake_db_read)

    async def exercise() -> None:
        with _runtime.forecast_read_session() as outer:
            first = await _runtime.fetch_rows(object(), "SELECT 1", {})
            with _runtime.forecast_read_session() as inner:
                assert inner is outer
                second = await _runtime.fetch_rows(object(), "SELECT 1", {})
                assert first == second == [{"value": 1}]
            assert outer.query_count == 1

    asyncio.run(exercise())
    assert len(calls) == 1


def test_training_evaluation_caps_zero_breeze_and_preserves_controlled_sharp_breeze(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """本追い切り0本は上限Cへ制限し、鋭伸後の終い重点調整はtrend下限5.0で評価する。"""

    async def fake_fetch_rows(*_args: object, **_kwargs: object) -> list[dict[str, object]]:
        return [
            {
                "horse_number": 1,
                "horse_id": "H001",
                "horse_name": "軽め調整馬",
                "valid_four_furlongs_count": 6,
                "breeze_count": 0,
                "sharp_breeze_count": 0,
                "best_4f_seconds": 59.3,
                "best_breeze_4f_seconds": None,
                "latest_breeze_non_decel": False,
                "training_center": "美浦",
                "lap_400_200_seconds": 14.2,
                "lap_200_0_seconds": 13.8,
                "condition_score": 8.5,
                "trend_score": 8.5,
            },
            {
                "horse_number": 2,
                "horse_id": "H002",
                "horse_name": "終い重点鋭伸馬",
                "valid_four_furlongs_count": 5,
                "breeze_count": 5,
                "sharp_breeze_count": 2,
                "best_4f_seconds": 51.3,
                "best_breeze_4f_seconds": 51.3,
                "latest_breeze_non_decel": True,
                "training_center": "栗東",
                "lap_400_200_seconds": 12.4,
                "lap_200_0_seconds": 11.4,
                "condition_score": 8.5,
                "trend_score": 2.0,
            },
        ]

    monkeypatch.setattr(evaluation, "fetch_rows", fake_fetch_rows)
    output = asyncio.run(evaluation.build_race_training_evaluation_tool(object())(RACE_CODE))

    light = output.items[0]
    sharp = output.items[1]
    assert light.rank == "C"
    assert light.volume_tier == "light_only"
    assert light.best_breeze_4f_seconds is None
    assert "上限C評価" in light.rank_reason
    assert sharp.rank == "B"
    assert sharp.volume_tier == "high_volume_sharp"
    assert sharp.sharp_breeze_count == 2
    assert sharp.best_breeze_4f_seconds == 51.3


def test_training_condition_summary_excludes_light_only_from_high_performers() -> None:
    """本追い切り0本の軽め調整馬はhigh_performersから除外し、鋭伸本追い切り馬を採用する。"""

    rows = [
        {
            "horse_number": 1,
            "horse_id": "H001",
            "horse_name": "軽め調整馬",
            "valid_four_furlongs_count": 5,
            "breeze_count": 0,
            "sharp_breeze_count": 0,
            "best_4f_seconds": 59.5,
            "best_breeze_4f_seconds": None,
            "latest_breeze_non_decel": False,
            "lap_400_200_seconds": 14.0,
            "lap_200_0_seconds": 13.7,
            "condition_score": 8.5,
            "trend_score": 8.5,
        },
        {
            "horse_number": 2,
            "horse_id": "H002",
            "horse_name": "本追い切り馬",
            "valid_four_furlongs_count": 4,
            "breeze_count": 4,
            "sharp_breeze_count": 1,
            "best_4f_seconds": 52.0,
            "best_breeze_4f_seconds": 52.0,
            "latest_breeze_non_decel": True,
            "lap_400_200_seconds": 12.6,
            "lap_200_0_seconds": 11.7,
            "condition_score": 7.5,
            "trend_score": 2.5,
        },
    ]

    output = condition_summary._output(RACE_CODE, rows, 5)
    assert [item["horse_number"] for item in output.high_performers] == [2]
    assert output.high_performers[0]["trend_score"] == 5.0
    assert output.high_performers[0]["volume_tier"] == "high_volume_sharp"


def test_predict_race_probabilities_allow_partial_speed_isolates_unscored_runners(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """allow_partial_speed=Trueでは速度欠測馬をunscored_horse_numbersへ分離して相対確率を返す。"""

    boundary = RaceBoundary(
        race_code=RACE_CODE,
        race_date="2026-12-13",
        scheduled_start_at="2026-12-13T15:20:00+09:00",
        analysis_at="2026-12-13T14:00:00+09:00",
        history_before_at="2026-12-13T14:00:00+09:00",
    )
    observations = CurrentEntryObservations(
        race_code=RACE_CODE,
        analysis_at="2026-12-13T14:00:00+09:00",
        coverage_status="no_matching_notices",
        changes=[],
        confirmed_nonrunner_count=0,
        unverified_notice_count=0,
        runners=[],
    )
    cards = [
        {"horse_number": 1, "horse_id": "H001", "race_date": "2026-12-13"},
        {"horse_number": 2, "horse_id": "H002", "race_date": "2026-12-13"},
        {"horse_number": 3, "horse_id": "H003", "race_date": "2026-12-13"},
    ]

    async def fake_current_roster(
        _db: object, _race_code: str
    ) -> tuple[list[dict[str, object]], RaceBoundary, CurrentEntryObservations]:
        return cards, boundary, observations

    async def fake_status(_db: object, _race_code: str) -> SpeedQualityStatus:
        return SpeedQualityStatus(
            race_code=RACE_CODE,
            analysis_at="2026-12-13T14:00:00+09:00",
            history_before_date="2026-12-13",
            model_version="temporal-linear-v3-speed-2026-holdout",
            declared_entries=3,
            available_entries=2,
            missing_or_invalid_entries=1,
            status="missing_or_invalid_speed_rows",
            ready=False,
        )

    def make_row(horse_number: int, speed_score: float | None, win_prob: float | None) -> dict[str, object]:
        return {
            "race_code": RACE_CODE,
            "history_before_date": "2026-12-13",
            "model_version": "temporal-linear-v3-speed-2026-holdout",
            "market_free_model_version": "temporal-linear-v3-speed-market-free-diagnostic",
            "market_free_model_description": "diagnostic",
            "horse_number": horse_number,
            "horse_id": f"H00{horse_number}",
            "horse_name": f"馬{horse_number}",
            "starts": 5 if speed_score is not None else 0,
            "average_finish_position": 3.0 if speed_score is not None else None,
            "average_win_odds": 5.0 if speed_score is not None else None,
            "average_last_three_furlongs": 35.0 if speed_score is not None else None,
            "history_reliability": 0.8 if speed_score is not None else 0.0,
            "aptitude_score": 0.6,
            "recent_form_score": 0.6,
            "distance_aptitude_score": 0.5,
            "course_aptitude_score": 0.5,
            "closing_score": 0.5,
            "time_quality_score": 0.5,
            "speed_quality_score": speed_score,
            "speed_quality_coverage": 1.0 if speed_score is not None else None,
            "speed_baseline_level": "exact" if speed_score is not None else "unavailable",
            "historical_market_score": 0.5,
            "jockey_form_score": 0.5,
            "trainer_form_score": 0.5,
            "horse_jockey_form_score": 0.5,
            "raw_score": 2.0 if win_prob is not None else None,
            "market_free_raw_score": 1.5 if win_prob is not None else None,
            "market_free_utility": 0.4 if win_prob is not None else None,
            "market_support_utility": 0.2,
            "win_probability": win_prob,
            "market_free_probability": win_prob,
            "prediction_source": "temporal_linear_v3_speed",
        }

    async def fake_fetch_rows(*_args: object, **_kwargs: object) -> list[dict[str, object]]:
        return [
            make_row(1, 0.8, 0.6),
            make_row(2, 0.4, 0.4),
            make_row(3, None, None),
        ]

    monkeypatch.setattr(probabilities, "load_active_model", lambda: None)
    monkeypatch.setattr("jvdata_bridge_mcp.ml.live.current_roster", fake_current_roster)
    monkeypatch.setattr(probabilities, "get_speed_quality_status", fake_status)
    monkeypatch.setattr(probabilities, "fetch_rows", fake_fetch_rows)

    output = asyncio.run(
        probabilities.build_predict_race_probabilities_tool(object())(RACE_CODE, allow_partial_speed=True)
    )
    assert [item.horse_number for item in output.probabilities] == [1, 2]
    assert output.unscored_horse_numbers == [3]
    assert output.provenance["unscored_horse_numbers"] == [3]
    assert sum(item.win_probability for item in output.probabilities) == pytest.approx(1.0)
    assert any("unscored_horse_numbers" in note for note in output.limitations)


def test_odds_table_computes_synthetic_odds_and_late_compression_risk(monkeypatch: pytest.MonkeyPatch) -> None:
    """combinations指定時は合成オッズ、均等購入最小倍率、直前圧縮トリガミ警戒を返す。"""

    monkeypatch.setattr(obs_scope, "now_jst", lambda: datetime(2026, 12, 13, 14, 0, tzinfo=obs_scope.JST))

    async def fake_quinella(*_args: object, **_kwargs: object) -> list[dict[str, object]]:
        return [
            {
                "combination": comb,
                "horse_number_1": h1,
                "horse_number_2": h2,
                "odds": odd,
                "odds_status": "available",
                "popularity": idx,
                "snapshot_at": "2026-12-13T13:55:00",
                "data_stage_code": "1",
                "source_artifact_hash": "abc",
                "snapshot_row_count": 100,
                "matching_row_count": 3,
                "expected_horse_numbers": [1, 2, 3],
                "observed_horse_numbers": [1, 2, 3],
                "card_name_pairs": ["1:一", "2:二", "3:三"],
            }
            for idx, (comb, h1, h2, odd) in enumerate(
                [("0102", 1, 2, 3.0), ("0103", 1, 3, 6.0), ("0203", 2, 3, 9.0)], start=1
            )
        ]

    monkeypatch.setattr(odds_table, "fetch_rows", fake_quinella)
    quinella = asyncio.run(
        odds_table.build_odds_table_tool(object())(RACE_CODE, "quinella", combinations=["1-2", "1-3", "2-3"])
    )
    assert quinella.requested_synthetic_odds == pytest.approx(1.636)
    assert quinella.flat_stake_min_return_ratio == pytest.approx(1.0)
    assert quinella.late_compression_torigami_risk is True

    async def fake_wide(*_args: object, **_kwargs: object) -> list[dict[str, object]]:
        return [
            {
                "combination": comb,
                "horse_number_1": h1,
                "horse_number_2": h2,
                "odds": None,
                "odds_minimum": odd_min,
                "odds_maximum": odd_min + 0.5,
                "odds_status": "available",
                "popularity": idx,
                "snapshot_at": "2026-12-13T13:55:00",
                "data_stage_code": "1",
                "source_artifact_hash": "abc",
                "snapshot_row_count": 100,
                "matching_row_count": 2,
                "expected_horse_numbers": [1, 2, 3],
                "observed_horse_numbers": [1, 2, 3],
                "card_name_pairs": ["1:一", "2:二", "3:三"],
            }
            for idx, (comb, h1, h2, odd_min) in enumerate([("0102", 1, 2, 3.0), ("0103", 1, 3, 4.0)], start=1)
        ]

    monkeypatch.setattr(odds_table, "fetch_rows", fake_wide)
    wide = asyncio.run(odds_table.build_odds_table_tool(object())(RACE_CODE, "wide", combinations=["1-2", "1-3"]))
    assert wide.requested_synthetic_odds == pytest.approx(1.714)
    assert wide.flat_stake_min_return_ratio == pytest.approx(1.5)
    assert wide.late_compression_torigami_risk is False


def test_sql_gateway_allows_statistical_functions_and_guards_odds_occurrences() -> None:
    """統計集計関数を受理し、odds_history_occurrencesの無条件走査と事前参照を拒否する。"""

    sql = (
        "SELECT CORR(starters, distance_meters), REGR_SLOPE(starters, distance_meters), "
        "PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY distance_meters), "
        "MODE() WITHIN GROUP (ORDER BY venue_code), "
        "WIDTH_BUCKET(distance_meters, 1000, 3600, 5) FROM jv_data.races"
    )
    assert validate_custom_select(sql, allowed_schemas=ALLOWED_SCHEMAS, pre_race_mode=False)

    with pytest.raises(JvDataUnsafeQueryError):
        validate_custom_select(
            "SELECT * FROM jv_mart.odds_history_occurrences",
            allowed_schemas=ALLOWED_SCHEMAS,
            pre_race_mode=False,
        )
    with pytest.raises(JvDataUnsafeQueryError):
        validate_custom_select(
            "SELECT * FROM jv_mart.odds_history_occurrences WHERE race_id = '2026121306050411'",
            allowed_schemas=ALLOWED_SCHEMAS,
            pre_race_mode=True,
        )
    with pytest.raises(JvDataUnsafeQueryError):
        validate_custom_select(
            "SELECT * FROM jv_data.win_place_odds_observations WHERE race_id = '2026121306050411'",
            allowed_schemas=ALLOWED_SCHEMAS,
            pre_race_mode=True,
        )


def test_recent_form_exposes_last_three_furlongs_rank() -> None:
    """近走SQLが完走馬間の上がり3ハロン順位を算出し、モデルへ保持できる。"""

    assert "last_three_furlongs_rank" in recent_form._SQL
    assert "RANK() OVER" in recent_form._SQL
    item = recent_form.RaceRecentFormItem(
        horse_id="H001",
        running_style="closer",
        last_three_furlongs_seconds=36.1,
        last_three_furlongs_rank=1,
    )
    assert item.last_three_furlongs_rank == 1


def test_condition_changes_emit_age_apprentice_and_expedition_tags() -> None:
    """混合戦3歳、減量継続騎乗、東西遠征の記述タグを条件一致時のみ付与する。"""

    row: dict[str, object] = {
        "race_date": "2026-10-18",
        "current_venue_code": "09",
        "current_meeting_day": 8,
        "current_track": "平地 ダート 右回り",
        "previous_track_name": "平地 ダート 右回り",
        "previous_race_code": "2026092006040508",
        "previous_race_date": "2026-09-20",
        "horse_id": "H010",
        "horse_age": 3,
        "field_min_age": 3,
        "field_max_age": 6,
        "current_class_name": "1勝クラス",
        "previous_class_name": "1勝クラス",
        "current_distance": 1400,
        "previous_distance": 1400,
        "current_assigned_weight": 54.0,
        "previous_assigned_weight": 54.0,
        "current_jockey_name": "若手 騎手",
        "previous_jockey_name": "若手騎手",
        "current_apprentice_code": "3",
        "current_affiliation_name": "関東",
    }
    change = condition_changes._build_condition_changes(row, condition_changes._make_last_start(row))
    assert "mixed_age_3yo_vs_older" in change.condition_shock_tags
    assert "retained_apprentice_allowance" in change.condition_shock_tags
    assert "east_to_west_expedition" in change.condition_shock_tags
    assert "west_to_east_expedition" not in change.condition_shock_tags

    switched = dict(row, current_jockey_name="別騎手", current_affiliation_name="関西", current_venue_code="05")
    change_switched = condition_changes._build_condition_changes(
        switched, condition_changes._make_last_start(switched)
    )
    assert "retained_apprentice_allowance" not in change_switched.condition_shock_tags
    assert "west_to_east_expedition" in change_switched.condition_shock_tags
    assert "east_to_west_expedition" not in change_switched.condition_shock_tags

    older = dict(row, horse_age=5, race_date="2026-03-10")
    change_older = condition_changes._build_condition_changes(older, condition_changes._make_last_start(older))
    assert "mixed_age_3yo_vs_older" not in change_older.condition_shock_tags


def test_training_slope_normalization_and_facility_combo_flag() -> None:
    """英語training_type('slope'/'woodchip')を正しく坂路/コース判定し併用フラグを保持する。"""

    assert training_norm.is_slope_training_type("slope") is True
    assert training_norm.is_slope_training_type("坂路") is True
    assert training_norm.is_slope_training_type("woodchip") is False
    assert training_norm.breeze_threshold_seconds("slope") == 58.0
    assert training_norm.breeze_threshold_seconds("woodchip") == 57.0
    assert training_norm.is_sharp_breeze_session("slope", 53.2, 12.4, 12.1) is True
    assert training_norm.is_sharp_breeze_session("woodchip", 53.2, 12.4, 12.1) is False
    assert training_norm.is_sharp_breeze_session("woodchip", 52.8, 12.0, 11.7) is True
    assert "LOWER(COALESCE(s.training_type, '')) = 'slope'" in evaluation._SQL
    assert "has_facility_combo" in evaluation._SQL

    item = evaluation._item_from_row(
        {
            "horse_number": 5,
            "horse_id": "H050",
            "horse_name": "併用テスト",
            "valid_four_furlongs_count": 6,
            "breeze_count": 5,
            "sharp_breeze_count": 2,
            "has_facility_combo": True,
            "best_4f_seconds": 52.1,
            "best_breeze_4f_seconds": 52.1,
            "latest_breeze_non_decel": True,
            "training_center": "1",
            "lap_400_200_seconds": 12.4,
            "lap_200_0_seconds": 12.0,
            "condition_score": 7.5,
            "trend_score": 6.5,
        }
    )
    assert item.has_facility_combo is True
    assert item.volume_tier == "high_volume_sharp"


def test_condition_changes_emit_class_up_gelding_and_female_switch_tags() -> None:
    """圧勝昇級・去勢1〜3戦目・牝馬限定往復の各ショックタグを正確に付与する。"""

    base_row: dict[str, object] = {
        "race_date": "2026-11-15",
        "current_venue_code": "05",
        "current_meeting_day": 4,
        "current_track": "平地 芝 左回り",
        "previous_track_name": "平地 芝 左回り",
        "previous_race_code": "2026101805040405",
        "previous_race_date": "2026-10-18",
        "horse_id": "H099",
        "horse_age": 3,
        "field_min_age": 3,
        "field_max_age": 5,
        "current_class_name": "1勝クラス",
        "previous_class_name": "未勝利",
        "current_class_fact": {"is_female_only": False},
        "previous_class_fact": {"is_female_only": True},
        "current_distance": 1600,
        "previous_distance": 1600,
        "current_assigned_weight": 54.0,
        "previous_assigned_weight": 54.0,
        "current_jockey_name": "騎手A",
        "previous_jockey_name": "騎手A",
        "previous_finish_position": 1,
        "previous_time_difference_seconds": -0.4,
        "current_sex_code": "2",
        "previous_sex_code": "2",
    }
    change = condition_changes._build_condition_changes(base_row, condition_changes._make_last_start(base_row))
    assert "class_up_dominant_prior_win" in change.condition_shock_tags
    assert "female_only_to_mixed_sex" in change.condition_shock_tags
    assert "mixed_sex_to_female_only" not in change.condition_shock_tags

    relief_row = dict(
        base_row,
        current_class_fact={"is_female_only": True},
        previous_class_fact={"is_female_only": False},
        previous_time_difference_seconds=-0.1,
    )
    change_relief = condition_changes._build_condition_changes(
        relief_row, condition_changes._make_last_start(relief_row)
    )
    assert "class_up_dominant_prior_win" not in change_relief.condition_shock_tags
    assert "mixed_sex_to_female_only" in change_relief.condition_shock_tags

    geld1 = dict(base_row, current_sex_code="3", previous_sex_code="1")
    change_g1 = condition_changes._build_condition_changes(geld1, condition_changes._make_last_start(geld1))
    assert "first_run_after_gelding" in change_g1.condition_shock_tags
    assert "second_or_third_run_after_gelding" not in change_g1.condition_shock_tags

    geld2 = dict(base_row, current_sex_code="3", previous_sex_code="3", prev2_sex_code="1")
    change_g2 = condition_changes._build_condition_changes(geld2, condition_changes._make_last_start(geld2))
    assert "second_or_third_run_after_gelding" in change_g2.condition_shock_tags

    geld3 = dict(base_row, current_sex_code="3", previous_sex_code="3", prev2_sex_code="3", prev3_sex_code="1")
    change_g3 = condition_changes._build_condition_changes(geld3, condition_changes._make_last_start(geld3))
    assert "second_or_third_run_after_gelding" in change_g3.condition_shock_tags


def test_entries_list_exposes_debut_birth_breeder_and_auction_price(monkeypatch: pytest.MonkeyPatch) -> None:
    """entries_listが生年月日・生産者・対象日以前セリ価格を正規化して返す。"""

    captured_params: dict[str, object] = {}

    async def fake_fetch(db: object, sql: str, params: dict[str, object], **kwargs: object) -> list[dict[str, object]]:
        assert "final_win_odds" not in sql
        assert "jv_mart.horse_market_prices" in sql
        assert "< :target_date" in sql
        captured_params.update(params)
        return [
            {
                "race_code": "2026121306050405",
                "horse_number": 3,
                "horse_id": "2024100001",
                "horse_name": "デビューホース",
                "birth_date": date(2024, 2, 11),
                "breeder_name": " ノーザンファーム ",
                "auction_price_yen": 66000000,
                "apprentice_code": "0",
            }
        ]

    monkeypatch.setattr(entries, "fetch_rows", fake_fetch)
    out = asyncio.run(entries.build_entries_list_tool(object())("2026121306050405"))
    assert captured_params["target_date"] == date(2026, 12, 13)
    assert out.entries[0].birth_date == "2024-02-11"
    assert out.entries[0].breeder_name == "ノーザンファーム"
    assert out.entries[0].auction_price_yen == 66_000_000
