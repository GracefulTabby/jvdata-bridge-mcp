"""平地の距離から、JRAの先頭端数を含むラップ区間長およびPCI/RPCIラップ指標を算出する。"""

from __future__ import annotations

from collections.abc import Sequence


def lap_segment_lengths(distance: int | None, track_code: str | None) -> list[int] | None:
    if not distance or not track_code or track_code[:1] not in {"1", "2"}:
        return None
    full, remainder = divmod(distance, 200)
    return ([remainder] if remainder else []) + [200] * full


def opening_segment_meters(distance: int | None, track_code: str | None, segments: int) -> int | None:
    lengths = lap_segment_lengths(distance, track_code)
    return sum(lengths[:segments]) if lengths and len(lengths) >= segments else None


def lap_window_comparison(distance: int | None, track_code: str | None, segments: int) -> dict[str, object]:
    """冒頭の実区間長と終盤600/800mの重複・未計測区間を記述する。"""

    opening = opening_segment_meters(distance, track_code, segments)
    closing = segments * 200 if opening is not None and distance and distance >= segments * 200 else None
    if opening is None or closing is None or distance is None:
        return {
            "status": "unavailable",
            "opening_meters": opening,
            "closing_meters": closing,
            "overlap_meters": None,
            "uncovered_middle_meters": None,
            "equal_length_windows": None,
        }
    return {
        "status": "available",
        "opening_meters": opening,
        "closing_meters": closing,
        "overlap_meters": max(0, opening + closing - distance),
        "uncovered_middle_meters": max(0, distance - opening - closing),
        "equal_length_windows": opening == closing,
        "semantics": "recorded_opening_segments_vs_official_closing_600_or_800m; not_whole_race_pace",
    }


def compute_pci(
    distance_meters: int | None,
    elapsed_seconds: float | None,
    last_three_furlongs_seconds: float | None,
    track_code: str | None = None,
) -> float | None:
    """平地競走（>600m）におけるTARGET準拠のPCI（ペースチェンジ指数）を算出する。

    式: PCI = (((走破タイム - 上がり3F) / ((距離 - 600) / 600)) / 上がり3F) * 100 - 50
    50が前後イーブン基準。50超は後半加速（瞬発力型）、50未満は前半負荷（持続・消耗型）。
    障害競走または距離800m未満・欠測時はNoneを返す。
    """

    if track_code is not None and track_code[:1] not in {"1", "2"}:
        return None
    if (
        distance_meters is None
        or distance_meters <= 600
        or elapsed_seconds is None
        or last_three_furlongs_seconds is None
        or last_three_furlongs_seconds <= 0
        or elapsed_seconds <= last_three_furlongs_seconds
    ):
        return None
    pre_3f_distance = distance_meters - 600
    pace_3f_equiv = (float(elapsed_seconds) - float(last_three_furlongs_seconds)) * 600.0 / float(pre_3f_distance)
    if pace_3f_equiv <= 0:
        return None
    return round((pace_3f_equiv / float(last_three_furlongs_seconds)) * 100.0 - 50.0, 2)


def compute_rpci(
    distance_meters: int | None,
    track_code: str | None,
    race_laps: Sequence[float | None] | None = None,
    *,
    winning_time_seconds: float | None = None,
    back_3f_seconds: float | None = None,
) -> float | None:
    """平地競走全体のRPCI（レースペースチェンジ指数）を算出する。"""

    if track_code is not None and track_code[:1] not in {"1", "2"}:
        return None
    if distance_meters is None or distance_meters <= 600:
        return None

    total_time = winning_time_seconds
    closing_3f = back_3f_seconds
    expected_lengths = lap_segment_lengths(distance_meters, track_code) if track_code else None

    if race_laps and all(isinstance(v, (int, float)) and float(v) > 0 for v in race_laps):
        clean_laps = [float(v) for v in race_laps if v is not None]
        if (expected_lengths is None or len(clean_laps) == len(expected_lengths)) and len(clean_laps) >= 4:
            if total_time is None or total_time <= 0:
                total_time = sum(clean_laps)
            if closing_3f is None or closing_3f <= 0:
                closing_3f = sum(clean_laps[-3:])

    return compute_pci(distance_meters, total_time, closing_3f, track_code)


def classify_lap_regime(rpci: float | None) -> str | None:
    """RPCI値からラップ構造（持続消耗戦 / 平均 / 瞬発力戦）を記述分類する。"""

    if rpci is None:
        return None
    if rpci < 48.0:
        return "sustained_pace"
    if rpci > 52.0:
        return "closing_sprint"
    return "balanced_pace"


def final_furlong_deceleration(
    distance_meters: int | None,
    track_code: str | None,
    race_laps: Sequence[float | None] | None,
) -> float | None:
    """平地レースのラスト1F減速幅（L1 - L2 秒）を返す。負値は終盤加速ラップ、正値は減速ラップ。"""

    lengths = lap_segment_lengths(distance_meters, track_code)
    if not lengths or len(lengths) < 2 or not race_laps or len(race_laps) != len(lengths):
        return None
    if lengths[-1] != 200 or lengths[-2] != 200:
        return None
    l2 = race_laps[-2]
    l1 = race_laps[-1]
    if not isinstance(l2, (int, float)) or not isinstance(l1, (int, float)) or l2 <= 0 or l1 <= 0:
        return None
    return round(float(l1) - float(l2), 2)
