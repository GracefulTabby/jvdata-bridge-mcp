"""走路・競走種別・クラスの条件比較を区別する。"""

from jvdata_bridge_mcp.tools.race.condition_changes import _build_condition_changes, _make_last_start


def comparison(current: str, previous: str) -> object:
    row = dict(
        current_track=current,
        previous_track_name=previous,
        previous_race_code="past",
        horse_id="h",
        current_class_name="1勝クラス",
        previous_class_name="オープン",
        current_distance=1800,
        previous_distance=2860,
        current_assigned_weight=57,
        previous_assigned_weight=60,
    )
    return _build_condition_changes(row, _make_last_start(row))


def test_inner_outer_or_direction_change_is_not_turf_dirt_change() -> None:
    change = comparison("平地 芝 右回り 内回り", "平地 芝 左回り 外回り")
    assert change.surface.current == change.surface.previous == "芝"
    assert change.surface.changed is False
    assert change.course_direction.changed is True
    assert change.course_layout.current == "inner" and change.course_layout.previous == "outer"
    assert change.track_configuration.changed is True
    assert change.race_class.comparable is True


def test_jump_to_flat_has_physical_deltas_without_class_ability_comparison() -> None:
    change = comparison("平地 芝 右回り", "障害 芝 右回り")
    assert change.race_domain.current == "flat" and change.race_domain.previous == "jump"
    assert change.surface.changed is False
    assert change.race_class.change == "incomparable"
    assert change.race_class.rank_delta is None
    assert change.assigned_weight_change == -3 and change.assigned_weight_comparable is False
    assert change.distance.delta == -1060 and change.distance_comparable is False
    assert "not_verified_rest" in change.interval_semantics


def test_unknown_layout_and_no_history_are_unknown() -> None:
    change = comparison("平地 芝 右回り", "平地 芝 左回り")
    assert change.course_layout.changed is None
    missing = _build_condition_changes(dict(current_track="平地 ダート 右回り", current_class_name="未勝利"), None)
    assert missing.race_class.change == "unknown"
    assert missing.race_class.comparable is None
    assert missing.surface.changed is None


def test_frame_shift_campaign_index_and_shock_tags() -> None:
    row = dict(
        race_date="2026-12-13",
        previous_race_date="2026-11-29",
        current_track="平地 ダート 右回り",
        previous_track_name="平地 芝 右回り",
        previous_race_code="2026112905050911",
        horse_id="h1",
        current_class_name="2勝クラス",
        previous_class_name="2勝クラス",
        current_distance=1200,
        previous_distance=1600,
        current_assigned_weight=55.0,
        previous_assigned_weight=57.0,
        current_frame_number=2,
        previous_frame_number=7,
        previous_time_difference_seconds=0.1,
        prior_campaign_starts=1,
        career={"stored_jra_starts": 5, "same_surface_starts": 0, "same_surface_distance_starts": 0},
    )
    change = _build_condition_changes(row, _make_last_start(row))
    assert change.frame.current == 2 and change.frame.previous == 7
    assert change.frame.delta == -5 and change.frame.direction == "内枠替わり"
    assert change.starts_in_current_campaign == 2
    assert set(change.condition_shock_tags) == {
        "distance_shortening_200m_plus",
        "distance_shortening_400m_plus",
        "surface_switch_turf_to_dirt",
        "weight_drop_2kg_plus",
        "outer_to_inner_frame_shift",
        "second_run_after_60d_jra_gap",
        "tight_turnaround_after_close_effort",
        "first_stored_jra_surface",
    }

    close_defeat_row = dict(row, previous_finish_position=4)
    close_defeat = _build_condition_changes(close_defeat_row, _make_last_start(close_defeat_row))
    assert "prior_close_defeat_within_0.2s" in close_defeat.condition_shock_tags
