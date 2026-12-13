"""対象レースの直前21日調教を本追い切り基準・終いラップ付きで評価するMCPツール。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Callable

from pydantic import BaseModel, ConfigDict, Field

from jvdata_bridge_mcp.database import JvDataDatabase
from jvdata_bridge_mcp.tools._race_boundary import training_before_target_sql
from jvdata_bridge_mcp.tools._runtime import fetch_rows
from jvdata_bridge_mcp.tools._text import clean_whitespace
from jvdata_bridge_mcp.tools.training._normalization import (
    classify_volume_tier,
    display_training_center,
    is_sharp_closing_lap,
    lap_acceleration_profile,
    parse_horse_number_int,
    row_int,
    sharp_breeze_sql,
    slope_training_sql,
    valid_four_furlongs_sql,
    valid_training_quality_sql,
)

RaceCode = Annotated[str, Field(description="対象レースを識別する16桁のレースコード")]

EVALUATION_SEMANTICS = "relative_to_self_breeze_training_rank"
_VALID_FOUR_FURLONGS = valid_four_furlongs_sql("s.four_furlongs_seconds")
_VALID_QUALITY = valid_training_quality_sql("s")
_IS_SLOPE = slope_training_sql("s.training_type")
_SHARP_BREEZE = sharp_breeze_sql("s")


class RaceTrainingEvaluationItem(BaseModel):
    """出走馬1頭の直前調教評価。"""

    model_config = ConfigDict(extra="forbid")

    horse_number: int | None = Field(default=None, description="出走表上の馬番（1〜18）")
    horse_name: str = Field(description="馬名")
    ketto_toroku_bango: str = Field(description="競走馬登録番号")
    training_center: str | None = Field(default=None, description="最新の比較可能な調教拠点")
    rank: str | None = Field(default=None, description="追い切り基準の自己内相対4F評価。A〜D、比較不能時はnull")
    comparable_session_count: int = 0
    breeze_count: int = Field(default=0, description="直前21日の本追い切り本数（坂路<=58s / コース<=57s）")
    sharp_breeze_count: int = Field(
        default=0,
        description="直前21日の終い鋭伸（加速または同ラップかつ坂路<=12.3s/コース<=11.8s）本追い切り本数",
    )
    volume_tier: str = Field(
        default="none",
        description="調教負荷区分（high_volume_sharp/high_volume_standard/standard_breeze/light_only/none）",
    )
    has_facility_combo: bool = Field(
        default=False,
        description="直前21日に坂路とコース双方で本追い切りを消化した併用調整か",
    )
    best_4f_seconds: float | None = Field(default=None, description="直前21日の最良4F時計（秒）")
    best_breeze_4f_seconds: float | None = Field(
        default=None, description="直前21日の本追い切り最良4F時計（秒）。本追い切り0本時はnull"
    )
    best_last_1f_seconds: float | None = Field(default=None, description="基準追い切りの終い1F（秒）")
    lap_profile: str | None = Field(default=None, description="終い2F→1Fの脚色（accelerating/even/decelerating）")
    missing_reason: str | None = None
    fitness_inference: str | None = None
    effort_and_pairing: str = "unknown"
    rank_reason: str = Field(description="評価ランクの根拠またはサンプル不足理由")
    score_semantics: str = Field(description="rankの意味")


class RaceTrainingEvaluationOutput(BaseModel):
    """出走馬ごとの直前調教評価。"""

    model_config = ConfigDict(extra="forbid")

    race_code: str = Field(description="レースコード")
    items: list[RaceTrainingEvaluationItem] = Field(description="出走馬別の調教評価")
    count: int = Field(description="評価対象の出走馬数")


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
), session_rows AS MATERIALIZED (
    SELECT
        c.horse_number,
        c.horse_id,
        c.horse_name,
        s.training_date,
        s.training_time,
        s.training_type,
        s.training_center_code,
        s.course_code,
        s.quality_status,
        s.four_furlongs_seconds,
        s.lap_400_200_seconds,
        s.lap_200_0_seconds,
        s.source_sequence,
        ({_IS_SLOPE}) AS is_slope,
        CASE
            WHEN {_IS_SLOPE} THEN s.four_furlongs_seconds <= 58.0
            ELSE s.four_furlongs_seconds <= 57.0
        END AS is_breeze,
        ({_SHARP_BREEZE}) AS is_sharp_breeze,
        ROW_NUMBER() OVER (
            PARTITION BY c.horse_id
            ORDER BY s.training_date DESC, s.training_time DESC NULLS LAST, s.source_sequence DESC NULLS LAST
        ) AS session_number
    FROM target_cards AS c
    CROSS JOIN target AS r
    JOIN LATERAL (
        SELECT
            s.training_date,
            s.training_time,
            s.training_type,
            s.training_center_code,
            s.course_code,
            s.quality_status,
            s.four_furlongs_seconds,
            s.lap_400_200_seconds,
            s.lap_200_0_seconds,
            s.source_sequence
        FROM jv_mart.training_sessions AS s
        WHERE s.horse_id = c.horse_id
          AND s.training_date >= r.race_date - INTERVAL '21 days'
          AND {training_before_target_sql("s", "r.race_date")}
          AND {_VALID_QUALITY}
          AND {_VALID_FOUR_FURLONGS}
        ORDER BY s.training_date DESC, s.training_time DESC NULLS LAST, s.source_sequence DESC NULLS LAST
        LIMIT 100
    ) AS s ON TRUE
), breeze_summary AS MATERIALIZED (
    SELECT
        horse_id,
        COUNT(*) FILTER (WHERE is_breeze) AS breeze_count,
        COUNT(*) FILTER (WHERE is_sharp_breeze) AS sharp_breeze_count,
        (
            COALESCE(BOOL_OR(is_breeze AND is_slope), FALSE)
            AND COALESCE(BOOL_OR(is_breeze AND NOT is_slope), FALSE)
        ) AS has_facility_combo,
        MIN(four_furlongs_seconds) AS best_4f_seconds,
        MIN(four_furlongs_seconds) FILTER (WHERE is_breeze) AS best_breeze_4f_seconds
    FROM session_rows
    GROUP BY horse_id
), latest_breeze AS MATERIALIZED (
    SELECT DISTINCT ON (horse_id)
        horse_id,
        (
            lap_200_0_seconds IS NOT NULL
            AND lap_400_200_seconds IS NOT NULL
            AND lap_200_0_seconds BETWEEN 5.0 AND 25.0
            AND lap_400_200_seconds BETWEEN 5.0 AND 25.0
            AND lap_200_0_seconds <= lap_400_200_seconds + 0.2
        ) AS latest_breeze_non_decel
    FROM session_rows
    WHERE is_breeze
    ORDER BY horse_id, session_number ASC
), latest_type AS MATERIALIZED (
    SELECT DISTINCT ON (horse_id)
        horse_id,
        training_type AS latest_training_type,
        training_center_code AS latest_center,
        course_code AS latest_course
    FROM session_rows
    ORDER BY horse_id, is_breeze DESC, four_furlongs_seconds ASC, session_number ASC
), comparable_all AS MATERIALIZED (
    SELECT
        s.*,
        COUNT(*) FILTER (WHERE s.is_breeze) OVER (PARTITION BY s.horse_id) AS cohort_breeze_count
    FROM session_rows AS s
    JOIN latest_type AS lt
      ON lt.horse_id = s.horse_id
     AND lt.latest_training_type IS NOT DISTINCT FROM s.training_type
     AND lt.latest_center IS NOT DISTINCT FROM s.training_center_code
     AND lt.latest_course IS NOT DISTINCT FROM s.course_code
), comparable_rows AS MATERIALIZED (
    SELECT
        s.*,
        ROW_NUMBER() OVER (
            PARTITION BY s.horse_id
            ORDER BY s.training_date DESC, s.training_time DESC NULLS LAST, s.session_number
        ) AS comparable_number
    FROM comparable_all AS s
    WHERE s.cohort_breeze_count < 2 OR s.is_breeze
), stats AS MATERIALIZED (
    SELECT
        horse_id,
        COUNT(*) AS valid_four_furlongs_count,
        AVG(four_furlongs_seconds) AS average_four_furlongs_seconds,
        STDDEV_POP(four_furlongs_seconds) AS deviation_four_furlongs_seconds,
        AVG(four_furlongs_seconds) FILTER (WHERE comparable_number <= 2) AS recent_average_four_furlongs_seconds,
        AVG(four_furlongs_seconds) FILTER (WHERE comparable_number > 2) AS older_average_four_furlongs_seconds
    FROM comparable_rows
    GROUP BY horse_id
), anchor AS MATERIALIZED (
    SELECT DISTINCT ON (horse_id)
        horse_id,
        training_date,
        training_center_code,
        four_furlongs_seconds,
        lap_400_200_seconds,
        lap_200_0_seconds
    FROM comparable_rows
    ORDER BY horse_id, is_breeze DESC, four_furlongs_seconds ASC, comparable_number ASC
)
SELECT
    c.horse_number,
    c.horse_id,
    c.horse_name,
    COALESCE(stats.valid_four_furlongs_count, 0) AS valid_four_furlongs_count,
    COALESCE(bs.breeze_count, 0) AS breeze_count,
    COALESCE(bs.sharp_breeze_count, 0) AS sharp_breeze_count,
    COALESCE(bs.has_facility_combo, FALSE) AS has_facility_combo,
    bs.best_4f_seconds,
    bs.best_breeze_4f_seconds,
    COALESCE(lb.latest_breeze_non_decel, FALSE) AS latest_breeze_non_decel,
    anchor.training_date AS latest_training_date,
    anchor.training_center_code AS training_center,
    anchor.lap_400_200_seconds,
    anchor.lap_200_0_seconds,
    CASE
        WHEN stats.valid_four_furlongs_count IS NULL OR stats.valid_four_furlongs_count = 0 THEN NULL
        WHEN stats.deviation_four_furlongs_seconds IS NULL OR stats.deviation_four_furlongs_seconds = 0 THEN 5.0
        ELSE GREATEST(
            0.0,
            LEAST(
                10.0,
                ROUND((5.0 + ((stats.average_four_furlongs_seconds - anchor.four_furlongs_seconds)
                    / stats.deviation_four_furlongs_seconds) * 2.0)::numeric, 1)::double precision
            )
        )
    END AS condition_score,
    CASE
        WHEN stats.valid_four_furlongs_count IS NULL OR stats.valid_four_furlongs_count = 0 THEN NULL
        WHEN stats.deviation_four_furlongs_seconds IS NULL OR stats.deviation_four_furlongs_seconds = 0
            OR stats.older_average_four_furlongs_seconds IS NULL THEN 5.0
        ELSE GREATEST(
            0.0,
            LEAST(
                10.0,
                ROUND((5.0 + ((stats.older_average_four_furlongs_seconds
                    - stats.recent_average_four_furlongs_seconds)
                    / stats.deviation_four_furlongs_seconds) * 2.0)::numeric, 1)::double precision
            )
        )
    END AS trend_score
FROM target_cards AS c
LEFT JOIN breeze_summary AS bs ON bs.horse_id = c.horse_id
LEFT JOIN latest_breeze AS lb ON lb.horse_id = c.horse_id
LEFT JOIN stats ON stats.horse_id = c.horse_id
LEFT JOIN anchor ON anchor.horse_id = c.horse_id
ORDER BY c.horse_number
LIMIT :limit
"""


def _rank(score: float | None) -> tuple[str | None, str]:
    """condition/trend平均をA〜Dの相対評価へ変換する。"""

    if score is None:
        return None, "比較可能な有効4F時計がありません（サンプル不足）"
    if score >= 7.5:
        return "A", "追い切り基準での自己比較と直近傾向がともに優秀"
    if score >= 5.5:
        return "B", "追い切り基準で良好または加速傾向"
    if score >= 4.0:
        return "C", "自己内で標準的な調教内容"
    return "D", "自己平均比で控えめな時計内容"


def _item_from_row(row: Mapping[str, object]) -> RaceTrainingEvaluationItem:
    """SQL集計行を公開itemへ変換する。"""

    valid_count = row_int(row, "valid_four_furlongs_count")
    has_explicit_breeze = "breeze_count" in row
    breeze_count = row_int(row, "breeze_count")
    sharp_breeze_count = row_int(row, "sharp_breeze_count")
    is_light_only = has_explicit_breeze and breeze_count == 0 and valid_count > 0

    condition_raw = row.get("condition_score")
    condition = float(condition_raw) if isinstance(condition_raw, (int, float)) else None
    sharp_anchor = is_sharp_closing_lap(row)
    if condition is not None and sharp_anchor and not is_light_only:
        condition = min(10.0, round(condition + 0.5, 1))
    trend_raw = row.get("trend_score")
    trend = float(trend_raw) if isinstance(trend_raw, (int, float)) else None
    if (
        trend is not None
        and trend < 5.0
        and breeze_count >= 2
        and sharp_anchor
        and row.get("latest_breeze_non_decel") is True
    ):
        trend = 5.0
    values = [value for value in (condition, trend) if value is not None]
    score = sum(values) / len(values) if values else None
    rank, reason = _rank(score)
    if is_light_only and score is not None:
        rank = "C" if score >= 4.0 else "D"
        reason = "本追い切り0本（軽め調整のみ）のため上限C評価"

    lap_400_200 = (
        float(row["lap_400_200_seconds"]) if isinstance(row.get("lap_400_200_seconds"), (int, float)) else None
    )
    lap_200_0 = float(row["lap_200_0_seconds"]) if isinstance(row.get("lap_200_0_seconds"), (int, float)) else None
    _, lap_prof = lap_acceleration_profile(lap_400_200, lap_200_0)

    if rank is not None:
        reason = f"記述的評価: {reason}（有効4F {valid_count}本 / 本追い切り {breeze_count}本）"
    return RaceTrainingEvaluationItem(
        horse_number=parse_horse_number_int(row.get("horse_number")),
        horse_name=clean_whitespace(row.get("horse_name")) or "",
        ketto_toroku_bango=str(row.get("horse_id") or ""),
        training_center=display_training_center(row.get("training_center")),
        rank=rank,
        rank_reason=reason + "。同種・同センター・同コースの自己比較であり、状態の良否は未判定。",
        comparable_session_count=valid_count,
        breeze_count=breeze_count,
        sharp_breeze_count=sharp_breeze_count,
        volume_tier=classify_volume_tier(valid_count, breeze_count, sharp_breeze_count),
        has_facility_combo=bool(row.get("has_facility_combo")),
        best_4f_seconds=(
            round(float(row["best_4f_seconds"]), 1) if isinstance(row.get("best_4f_seconds"), (int, float)) else None
        ),
        best_breeze_4f_seconds=(
            round(float(row["best_breeze_4f_seconds"]), 1)
            if isinstance(row.get("best_breeze_4f_seconds"), (int, float))
            else None
        ),
        best_last_1f_seconds=round(lap_200_0, 1) if lap_200_0 is not None else None,
        lap_profile=lap_prof,
        missing_reason=None if score is not None else "no_comparable_HC_WC_clock",
        score_semantics=EVALUATION_SEMANTICS,
    )


def build_race_training_evaluation_tool(database: JvDataDatabase) -> Callable[..., object]:
    """共有read-only DBを注入したrace_training_evaluation関数を作る。"""

    async def race_training_evaluation(race_code: RaceCode) -> RaceTrainingEvaluationOutput:
        """対象レースの直前21日調教を本追い切り優先の自己内相対でA〜D評価する。"""

        rows = await fetch_rows(database, _SQL, {"race_code": race_code, "limit": 100})
        items = [_item_from_row(row) for row in rows]
        return RaceTrainingEvaluationOutput(race_code=race_code, items=items, count=len(items))

    return race_training_evaluation
