"""RA年齢条件と履歴の意味を検証する。"""

from jvdata_bridge_mcp.tools.race._class_facts import CLASS_NAMES, CLASS_RANKS, class_join_sql
from jvdata_bridge_mcp.tools.race.condition_changes import _SQL as CHANGES
from jvdata_bridge_mcp.tools.race.opponent_class import _items_from_rows
from jvdata_bridge_mcp.tools.race.recent_form import RaceRecentFormItem


def test_grade_is_not_a_substitute_for_jra_age_condition() -> None:
    sql = class_join_sql("r", "cl", "h.horse_age")
    assert "競走条件コード 5歳以上条件" in sql
    assert "distinct_conditions = 1" in sql
    assert "r.grade_name" in sql and "NULLIF(r.grade_name" not in sql
    assert "code_2005_race_types" in sql
    assert "code_2006_race_symbols" in sql
    assert "code_2008_weight_types" in sql
    assert CLASS_NAMES["005"] == "1勝クラス"
    assert CLASS_RANKS["999"] == 60
    assert "001" not in CLASS_RANKS


def test_text_and_class_fact_id_helpers() -> None:
    from jvdata_bridge_mcp.tools._text import (
        clean_person_name,
        clean_sentinel_name,
        clean_whitespace,
        normalize_horse_number,
        relevant_track_condition,
    )
    from jvdata_bridge_mcp.tools.race._class_facts import format_class_fact_id

    assert clean_whitespace("平地　芝 　　右回り 外回り") == "平地 芝 右回り 外回り"
    assert clean_person_name("戸崎　圭太") == "戸崎圭太"
    assert (
        clean_sentinel_name("下記以外　または未設定・未整備時の初期値(主に地方競馬・海外国際レースに関するデータ)")
        is None
    )
    assert normalize_horse_number("05") == 5
    assert normalize_horse_number(12) == 12
    assert relevant_track_condition("24", "未設定・未整備時の初期値(主に地方競馬)", "稍重") == "稍重"
    assert format_class_fact_id("2026121306050411", 4) == "jra-class:2026121306050411:age4"
    assert format_class_fact_id("2026121306050411", None) == "jra-class:2026121306050411:race"


def test_every_recent_run_can_expose_training_independent_facts() -> None:
    assert {
        "track_condition",
        "horse_age",
        "assigned_weight_kg",
        "jockey_id",
        "abnormality_code",
        "is_finisher",
        "margin_code",
        "winner_to_second_margin_seconds",
        "race_laps",
        "fact_id",
    } <= set(RaceRecentFormItem.model_fields)
    assert "all_stored_runs_searched" in CHANGES and "outside_jra_history" in CHANGES
    assert "ch.race_id <> :race_code" in CHANGES


def test_direct_meeting_does_not_require_opponent_in_top_three() -> None:
    row = dict(
        horse_number=1,
        horse_id="a",
        horse_name="A",
        run_number=1,
        past_race_code="2026010101010101",
        past_race_date="2026-01-01",
        class_name="1勝クラス",
        opponent_horse_id="b",
        opponent_horse_name="B",
        opponent_finish_position=5,
        in_current_field=True,
    )
    item = _items_from_rows([row])[0]
    assert not item.top_three_opponents
    assert item.current_field_opponents[0]["finish_position"] == 5
    assert item.fact_id == "jra-run:2026010101010101:a"


def test_odd_distance_laps_and_jump_do_not_invent_600m_opening() -> None:
    from jvdata_bridge_mcp.tools.race._laps import (
        classify_lap_regime,
        compute_pci,
        compute_rpci,
        final_furlong_deceleration,
        lap_segment_lengths,
        opening_segment_meters,
    )

    assert lap_segment_lengths(1700, "24") == [100] + [200] * 8
    assert opening_segment_meters(1700, "24", 3) == 500
    assert opening_segment_meters(1700, "24", 4) == 700
    assert opening_segment_meters(1800, "24", 3) == 600
    assert opening_segment_meters(2860, "54", 3) is None
    assert lap_segment_lengths(1000, None) is None

    # 東京芝2000m 1:58.0 (118.0s), 上がり33.5s -> 前半1400m=84.5s (3F換算36.214s) -> PCI = 58.1
    assert compute_pci(2000, 118.0, 33.5, "11") == 58.1
    # 中山ダ1200m 1:11.0 (71.0s), 上がり37.0s -> 前半600m=34.0s -> PCI = 41.89
    assert compute_pci(1200, 71.0, 37.0, "24") == 41.89
    # 障害競走はPCI/RPCI算出対象外
    assert compute_pci(2860, 190.0, 38.0, "54") is None

    tokyo_laps = [12.7, 11.4, 12.1, 12.3, 12.2, 12.0, 11.8, 11.3, 11.1, 11.1]
    rpci = compute_rpci(2000, "11", tokyo_laps)
    assert rpci == 58.1
    assert classify_lap_regime(rpci) == "closing_sprint"
    assert final_furlong_deceleration(2000, "11", tokyo_laps) == 0.0
    accel_laps = [*tokyo_laps[:-2], 11.4, 11.0]
    assert final_furlong_deceleration(2000, "11", accel_laps) == -0.4

