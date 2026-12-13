"""調教分析で共有する品質・時計境界・追い切り判定・自己内スコア計算。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from statistics import mean, pstdev
from typing import Final

FOUR_FURLONGS_MIN_SECONDS: Final[float] = 35.0
FOUR_FURLONGS_MAX_SECONDS: Final[float] = 100.0
VALID_QUALITY_STATUSES: Final[frozenset[str]] = frozenset({"ok", "valid"})
TRAINING_CENTER_NAMES: Final[dict[str, str]] = {
    "0": "美浦",
    "1": "栗東",
    "miho": "美浦",
    "ritto": "栗東",
    "美浦": "美浦",
    "栗東": "栗東",
}


def valid_four_furlongs_sql(column: str) -> str:
    """固定SQLで使う4ハロン時計の妥当性条件を返す。"""

    return f"{column} BETWEEN {FOUR_FURLONGS_MIN_SECONDS} AND {FOUR_FURLONGS_MAX_SECONDS}"


def valid_training_quality_sql(alias: str = "t") -> str:
    """固定SQLで使う正規化調教品質の条件を返す。"""

    return f"{alias}.quality_status IN ('ok', 'valid')"


def is_valid_training_quality(value: object) -> bool:
    """調教行が分析対象として許容された品質状態かを判定する。"""

    return str(value or "").strip().lower() in VALID_QUALITY_STATUSES


def display_training_center(value: object) -> str | None:
    """調教拠点コードを公開名へ正規化する。未知値はコードを保持する。"""

    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return TRAINING_CENTER_NAMES.get(text.lower(), text)


def parse_horse_number_int(value: object) -> int | None:
    """馬番を1〜18の整数へ変換する。変換不能ならNone。"""

    if isinstance(value, bool) or value is None:
        return None
    try:
        number = int(str(value).strip())
    except ValueError:
        return None
    return number if 1 <= number <= 18 else None


def horse_number_sort_key(value: object) -> tuple[int, str]:
    """馬番を数値順に並べ、異常値は末尾へ送る。"""

    text = str(value or "")
    try:
        return int(text), text
    except ValueError:
        return 99, text


def _row_float(row: Mapping[str, object], key: str) -> float | None:
    """SQL行の数値を安全にfloatへ変換する。"""

    value = row.get(key)
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def is_plausible_four_furlongs_seconds(value: float | None) -> bool:
    """分析に使える4ハロン時計かを判定する。"""

    return value is not None and FOUR_FURLONGS_MIN_SECONDS <= value <= FOUR_FURLONGS_MAX_SECONDS


def is_slope_training_type(training_type: object) -> bool:
    """調教種別が坂路（slope / 坂路）かを判定する。"""

    text = str(training_type or "").strip()
    return "slope" in text.lower() or "坂" in text


def slope_training_sql(column: str = "s.training_type") -> str:
    """固定SQLで使う坂路種別（slope / 坂路）の判定式を返す。"""

    return f"(LOWER(COALESCE({column}, '')) = 'slope' OR {column} LIKE '%坂%')"


def breeze_threshold_seconds(training_type: object) -> float:
    """調教種別に応じた本追い切り(4F時計)の閾値秒を返す。"""

    return 58.0 if is_slope_training_type(training_type) else 57.0


def classify_session_kind(training_type: object, four_furlongs: float | None) -> str:
    """4F時計から追い切り(breeze)と軽め調整(light_conditioning)を区別する。"""

    if not is_plausible_four_furlongs_seconds(four_furlongs):
        return "unknown"
    assert four_furlongs is not None
    return "breeze" if four_furlongs <= breeze_threshold_seconds(training_type) else "light_conditioning"


def lap_acceleration_profile(lap_400_200: float | None, lap_200_0: float | None) -> tuple[float | None, str | None]:
    """終い2F→1Fの加速差（正=加速）と脚色プロファイル区分を返す。"""

    if lap_400_200 is None or lap_200_0 is None:
        return None, None
    if not (5.0 <= lap_400_200 <= 25.0 and 5.0 <= lap_200_0 <= 25.0):
        return None, None
    delta = round(lap_400_200 - lap_200_0, 2)
    if delta >= 0.1:
        profile = "accelerating"
    elif delta >= -0.2:
        profile = "even"
    else:
        profile = "decelerating"
    return delta, profile


def sharp_breeze_sql(alias: str = "s") -> str:
    """固定SQLで使う終い鋭伸本追い切り（坂路<=58s&1F<=12.3s加速 / コース<=57s&1F<=11.8s加速）条件を返す。"""

    slope_expr = slope_training_sql(f"{alias}.training_type")
    return (
        f"(({slope_expr} AND {alias}.four_furlongs_seconds <= 58.0"
        f" AND {alias}.lap_200_0_seconds BETWEEN 5.0 AND 12.3)"
        f" OR (NOT {slope_expr} AND {alias}.four_furlongs_seconds <= 57.0"
        f" AND {alias}.lap_200_0_seconds BETWEEN 5.0 AND 11.8))"
        f" AND {alias}.lap_400_200_seconds BETWEEN 5.0 AND 25.0"
        f" AND {alias}.lap_200_0_seconds <= {alias}.lap_400_200_seconds"
    )


def is_sharp_breeze_session(
    training_type: object,
    four_furlongs: float | None,
    lap_400_200: float | None,
    lap_200_0: float | None,
) -> bool:
    """単一セッションが本追い切りかつ終い鋭伸ラップ（坂路<=12.3s / コース<=11.8s・加速以上）かを判定する。"""

    if classify_session_kind(training_type, four_furlongs) != "breeze":
        return False
    if lap_400_200 is None or lap_200_0 is None:
        return False
    if not (5.0 <= lap_400_200 <= 25.0 and 5.0 <= lap_200_0 <= 25.0):
        return False
    last_1f_limit = 12.3 if is_slope_training_type(training_type) else 11.8
    return lap_200_0 <= last_1f_limit and lap_200_0 <= lap_400_200


def classify_volume_tier(valid_count: int, breeze_count: int, sharp_breeze_count: int) -> str:
    """直前21日の有効本数・本追い切り本数・終い鋭伸本数から調教負荷区分を返す。"""

    if valid_count <= 0:
        return "none"
    if breeze_count <= 0:
        return "light_only"
    if breeze_count >= 4 and sharp_breeze_count >= 1:
        return "high_volume_sharp"
    if breeze_count >= 4:
        return "high_volume_standard"
    return "standard_breeze"


def row_int(row: Mapping[str, object], key: str, default: int = 0) -> int:
    """SQL行の数値を安全にintへ変換する。"""

    value = row.get(key)
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, (int, float)):
        return int(value)
    try:
        return int(str(value).strip())
    except ValueError:
        return default


def is_sharp_closing_lap(row: Mapping[str, object]) -> bool:
    """終い1F 11.8秒以下または終い加速ラップを鋭さ加点対象と判定する。"""

    last_1f = _row_float(row, "lap_200_0_seconds")
    prev_1f = _row_float(row, "lap_400_200_seconds")
    if last_1f is not None and 5.0 <= last_1f <= 11.8:
        return True
    _, profile = lap_acceleration_profile(prev_1f, last_1f)
    return profile == "accelerating"


def relative_training_scores(rows: Sequence[Mapping[str, object]]) -> tuple[float | None, float | None, int]:
    """直前期間の追い切り（不在時は全有効セッション）の同種4F時計から自己内scoreを返す。

    ``rows`` は新しい順に渡す。追い切り本数がある場合は最良追い切りを基準とし、
    週末の軽め調整で誤って低評価にならないようにする。品質不良・境界外時計は除外する。
    """

    valid_rows: list[Mapping[str, object]] = [
        row
        for row in rows
        if is_valid_training_quality(row.get("quality_status"))
        and is_plausible_four_furlongs_seconds(_row_float(row, "four_furlongs_seconds"))
    ]
    if not valid_rows:
        return None, None, 0

    breeze_rows = [
        row
        for row in valid_rows
        if classify_session_kind(row.get("training_type"), _row_float(row, "four_furlongs_seconds")) == "breeze"
    ]
    anchor = (
        min(breeze_rows, key=lambda row: _row_float(row, "four_furlongs_seconds") or float("inf"))
        if breeze_rows
        else valid_rows[0]
    )
    anchor_type = str(anchor.get("training_type") or "unknown")
    comparable_all = [
        row
        for row in valid_rows
        if str(row.get("training_type") or "unknown") == anchor_type
        and row.get("training_center_code") == anchor.get("training_center_code")
        and row.get("course_code") == anchor.get("course_code")
    ]
    comparable_breezes = [
        row
        for row in comparable_all
        if classify_session_kind(row.get("training_type"), _row_float(row, "four_furlongs_seconds")) == "breeze"
    ]
    comparable = comparable_breezes if len(comparable_breezes) >= 2 else comparable_all
    values = [value for row in comparable for value in [_row_float(row, "four_furlongs_seconds")] if value is not None]
    if not values:
        return None, None, 0

    anchor_time = _row_float(anchor, "four_furlongs_seconds")
    assert anchor_time is not None
    average = mean(values)
    deviation = pstdev(values)
    condition = 5.0 if deviation == 0 else _clamp_score(5.0 + ((average - anchor_time) / deviation) * 2.0)
    if is_sharp_closing_lap(anchor):
        condition = _clamp_score(condition + 0.5)

    recent_values = values[:2]
    older_values = values[2:]
    if deviation == 0 or not older_values:
        trend = 5.0
    else:
        recent_average = mean(recent_values)
        older_average = mean(older_values)
        trend = _clamp_score(5.0 + ((older_average - recent_average) / deviation) * 2.0)
    return round(condition, 1), round(trend, 1), len(comparable_all)


def _clamp_score(value: float) -> float:
    """自己内スコアを0〜10へ丸める。"""

    return max(0.0, min(10.0, round(value, 1)))
