"""直前21日の追い切り本数・軽め調整本数・コース別強度・終い鋭さから調教強度を計算するMCPツール。"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from typing import Annotated, Callable

from pydantic import BaseModel, ConfigDict, Field

from jvdata_bridge_mcp.database import JvDataDatabase
from jvdata_bridge_mcp.tools._race_boundary import training_before_target_sql
from jvdata_bridge_mcp.tools._runtime import fetch_rows
from jvdata_bridge_mcp.tools._text import clean_whitespace
from jvdata_bridge_mcp.tools.training._normalization import (
    classify_session_kind,
    horse_number_sort_key,
    is_plausible_four_furlongs_seconds,
    is_sharp_closing_lap,
    is_slope_training_type,
    is_valid_training_quality,
    parse_horse_number_int,
    valid_training_quality_sql,
)

RaceCode = Annotated[str, Field(description="対象レースを識別する16桁のレースコード")]

INTENSITY_SEMANTICS = (
    "直前21日の品質有効本数、坂路（強<=52.5s / 標準<=54.5s）・コース（強<=51.5s / 標準<=53.5s）別の追い切り強度、"
    "および終い1F11.8s以下または終い加速ラップを加点し0〜100へ上限設定した調教強度score"
)
_VALID_QUALITY = valid_training_quality_sql("s")


class TrainingIntensityItem(BaseModel):
    """出走馬1頭の直前調教強度。"""

    model_config = ConfigDict(extra="forbid")

    horse_number: int | None = Field(default=None, description="出走表上の馬番（1〜18）")
    horse_name: str = Field(description="馬名")
    intensity_score: float | None = Field(default=None, description="調教強度score。時計不足時はnull")
    intensity_label: str | None = Field(default=None, description="調教強度ラベル")
    session_count: int = Field(description="直前21日の有効品質セッション総数")
    breeze_count: int = Field(default=0, description="本追い切り（坂路<=58s/コース<=57s）本数")
    light_count: int = Field(default=0, description="軽め調整（15-15・キャンター等）本数")
    best_4f_seconds: float | None = Field(default=None, description="直前21日の最良4F時計（秒）")
    best_last_1f_seconds: float | None = Field(default=None, description="直前21日の最速終い1F時計（秒）")
    has_acceleration_lap: bool = Field(default=False, description="終い加速ラップの追い切りを含むか")


class TrainingIntensityAnalysisOutput(BaseModel):
    """出走馬別の直前調教強度。"""

    model_config = ConfigDict(extra="forbid")

    race_code: str = Field(description="レースコード")
    lookback_days: int = Field(description="参照したレース前日数")
    items: list[TrainingIntensityItem] = Field(description="出走馬別の調教強度")
    count: int = Field(description="対象出走馬数")
    score_semantics: str = Field(description="intensity scoreの意味")


_SQL = f"""
WITH target AS MATERIALIZED (
    SELECT race_date
    FROM jv_data.races
    WHERE race_id = :race_code
), target_cards AS MATERIALIZED (
    SELECT DISTINCT ON (c.race_id, c.horse_number)
        c.race_id,
        c.horse_number,
        c.horse_id,
        c.horse_name
    FROM jv_mart.race_cards AS c
    WHERE c.race_id = :race_code
      AND c.horse_number IS NOT NULL
      AND c.horse_id IS NOT NULL
    ORDER BY c.race_id, c.horse_number, c.horse_id
)
SELECT
    c.horse_number,
    c.horse_id,
    c.horse_name,
    s.training_date,
    s.training_time,
    s.training_type,
    s.quality_status,
    s.four_furlongs_seconds,
    s.lap_400_200_seconds,
    s.lap_200_0_seconds
FROM target_cards AS c
CROSS JOIN target AS r
LEFT JOIN LATERAL (
    SELECT
        s.training_date,
        s.training_time,
        s.training_type,
        s.quality_status,
        s.four_furlongs_seconds,
        s.lap_400_200_seconds,
        s.lap_200_0_seconds
    FROM jv_mart.training_sessions AS s
    WHERE s.horse_id = c.horse_id
      AND s.training_date >= r.race_date - INTERVAL '21 days'
      AND {training_before_target_sql("s", "r.race_date")}
      AND {_VALID_QUALITY}
    ORDER BY s.training_date DESC, s.training_time DESC NULLS LAST, s.source_sequence DESC NULLS LAST
    LIMIT 100
) AS s ON TRUE
ORDER BY c.horse_number, s.training_date DESC NULLS LAST, s.training_time DESC NULLS LAST
LIMIT :limit
"""


def _session_metrics(rows: list[Mapping[str, object]]) -> tuple[float | None, str | None, dict[str, object]]:
    """本数、コース別追い切り強度、終い鋭さから集計値を返す。"""

    sessions = [
        row
        for row in rows
        if row.get("training_date") is not None and is_valid_training_quality(row.get("quality_status"))
    ]
    if not sessions:
        return (
            None,
            None,
            {
                "breeze_count": 0,
                "light_count": 0,
                "best_4f_seconds": None,
                "best_last_1f_seconds": None,
                "has_acceleration_lap": False,
            },
        )
    strong = 0
    normal = 0
    breeze_count = 0
    light_count = 0
    sharp_count = 0
    f4_times: list[float] = []
    f1_times: list[float] = []
    for session in sessions:
        value = session.get("four_furlongs_seconds")
        four_furlongs = float(value) if isinstance(value, (int, float)) else None
        last_1f_raw = session.get("lap_200_0_seconds")
        last_1f = float(last_1f_raw) if isinstance(last_1f_raw, (int, float)) else None
        if last_1f is not None and 5.0 <= last_1f <= 25.0:
            f1_times.append(last_1f)
        if not is_plausible_four_furlongs_seconds(four_furlongs):
            continue
        assert four_furlongs is not None
        f4_times.append(four_furlongs)
        kind = classify_session_kind(session.get("training_type"), four_furlongs)
        if kind == "breeze":
            breeze_count += 1
        elif kind == "light_conditioning":
            light_count += 1

        is_slope = is_slope_training_type(session.get("training_type"))
        strong_cutoff = 52.5 if is_slope else 51.5
        normal_cutoff = 54.5 if is_slope else 53.5
        if four_furlongs <= strong_cutoff:
            strong += 1
        elif four_furlongs <= normal_cutoff:
            normal += 1
        if is_sharp_closing_lap(session) and kind == "breeze":
            sharp_count += 1

    base_score = min(40.0, len(sessions) * 5.0)
    score = min(100.0, base_score + (strong * 4.0 + normal * 2.0) * 5.0 + min(15.0, sharp_count * 5.0))
    label = "高" if score >= 70.0 else "中" if score >= 40.0 else "低"
    meta: dict[str, object] = {
        "breeze_count": breeze_count,
        "light_count": light_count,
        "best_4f_seconds": round(min(f4_times), 1) if f4_times else None,
        "best_last_1f_seconds": round(min(f1_times), 1) if f1_times else None,
        "has_acceleration_lap": sharp_count > 0,
    }
    return score, label, meta


def build_training_intensity_analysis_tool(database: JvDataDatabase) -> Callable[..., object]:
    """共有read-only DBを注入したtraining_intensity_analysis関数を作る。"""

    async def training_intensity_analysis(race_code: RaceCode) -> TrainingIntensityAnalysisOutput:
        """対象レースの直前21日について追い切り・軽め本数とコース別4F・終い鋭さ強度を返す。"""

        rows = await fetch_rows(database, _SQL, {"race_code": race_code, "limit": 2_000})
        grouped: defaultdict[str, list[dict[str, object]]] = defaultdict(list)
        cards: dict[str, Mapping[str, object]] = {}
        for row in rows:
            horse_id = str(row.get("horse_id") or "")
            if not horse_id:
                continue
            cards.setdefault(horse_id, row)
            if row.get("training_date") is not None:
                grouped[horse_id].append(row)
        items: list[TrainingIntensityItem] = []
        for row in sorted(cards.values(), key=lambda value: horse_number_sort_key(value.get("horse_number"))):
            horse_id = str(row.get("horse_id") or "")
            sessions = grouped[horse_id]
            score, label, meta = _session_metrics(sessions)
            items.append(
                TrainingIntensityItem(
                    horse_number=parse_horse_number_int(row.get("horse_number")),
                    horse_name=clean_whitespace(row.get("horse_name")) or "",
                    intensity_score=score,
                    intensity_label=label,
                    session_count=len(sessions),
                    breeze_count=int(meta["breeze_count"]),
                    light_count=int(meta["light_count"]),
                    best_4f_seconds=(
                        float(meta["best_4f_seconds"]) if isinstance(meta["best_4f_seconds"], (int, float)) else None
                    ),
                    best_last_1f_seconds=(
                        float(meta["best_last_1f_seconds"])
                        if isinstance(meta["best_last_1f_seconds"], (int, float))
                        else None
                    ),
                    has_acceleration_lap=bool(meta["has_acceleration_lap"]),
                )
            )
        items.sort(
            key=lambda item: (
                item.intensity_score is None,
                -(item.intensity_score or 0.0),
                horse_number_sort_key(item.horse_number),
            )
        )
        return TrainingIntensityAnalysisOutput(
            race_code=race_code,
            lookback_days=21,
            items=items,
            count=len(items),
            score_semantics=INTENSITY_SEMANTICS,
        )

    return training_intensity_analysis
