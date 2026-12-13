"""直前調教の本追い切り基準自己内scoreと順位分布を要約するMCPツール。"""

from __future__ import annotations

from collections.abc import Mapping
from statistics import mean
from typing import Annotated, Callable

from pydantic import BaseModel, ConfigDict, Field

from jvdata_bridge_mcp.database import JvDataDatabase
from jvdata_bridge_mcp.tools._race_boundary import training_before_target_sql
from jvdata_bridge_mcp.tools._runtime import fetch_rows
from jvdata_bridge_mcp.tools._text import clean_whitespace
from jvdata_bridge_mcp.tools.training._normalization import (
    classify_volume_tier,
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
Limit = Annotated[int, Field(description="上位候補およびranked_entriesの最大返却件数")]

SUMMARY_SCORE_SEMANTICS = (
    "各スコアは0〜10に制限した自己内の記述指標で、予測性能を主張しない。"
    "raw_condition_scoreは直前21日の最良本追い切り（坂路<=58s / コース<=57s、不在時は最新有効session）の4F時計を"
    "同種・同コース群の平均・母標準偏差で標準化し（終い鋭さ加点最大+0.5含む）、平均5、1標準偏差の短縮ごとに+2する。"
    "trend_scoreは直近2本平均とそれ以前の平均の差を標準化し、比較対象がない場合は5、比較不能時は両スコアともnull。"
    "combined_scoreは利用可能なraw_condition_scoreとtrend_scoreの算術平均。"
)
_VALID_FOUR_FURLONGS = valid_four_furlongs_sql("s.four_furlongs_seconds")
_VALID_QUALITY = valid_training_quality_sql("s")
_IS_SLOPE = slope_training_sql("s.training_type")
_SHARP_BREEZE = sharp_breeze_sql("s")


class TrainingConditionSummaryOutput(BaseModel):
    """対象レースの調教condition score分布と候補順位一覧。"""

    model_config = ConfigDict(extra="forbid")

    race_code: str = Field(description="レースコード")
    average_score: float | None = Field(default=None, description="各馬のcombined_scoreの平均")
    highest_score: float | None = Field(default=None, description="combined_scoreの最高値")
    lowest_score: float | None = Field(default=None, description="combined_scoreの最低値")
    distribution: dict[str, int] = Field(description="combined_score帯別件数")
    high_performers: list[dict[str, object]] = Field(description="combined_score上位候補（>=6.0、最大limit件）")
    low_performers: list[dict[str, object]] = Field(description="combined_score <= 4.0の下位候補")
    ranked_entries: list[dict[str, object]] = Field(
        default_factory=list, description="score順の出走馬一覧（最大limit件）"
    )
    selection: dict[str, object] = Field(description="候補抽出ルール")
    score_semantics: str = Field(description="サマリー集計値と各馬のスコア項目の意味")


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
        c.horse_id,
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
    bs.best_4f_seconds,
    bs.best_breeze_4f_seconds,
    COALESCE(lb.latest_breeze_non_decel, FALSE) AS latest_breeze_non_decel,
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
LIMIT :row_limit
"""


def _number_sort(row: Mapping[str, object]) -> int:
    num = parse_horse_number_int(row.get("horse_number"))
    return num if num is not None else 99


def _numeric(row: Mapping[str, object], key: str) -> float | None:
    """SQL値を有限のfloatへ変換する。"""

    value = row.get(key)
    return float(value) if isinstance(value, (int, float)) else None


def _is_light_only(row: Mapping[str, object]) -> bool:
    """本追い切り0本かつ軽め調整のみかを判定する。"""

    return (
        "breeze_count" in row and row_int(row, "breeze_count") == 0 and row_int(row, "valid_four_furlongs_count") > 0
    )


def _adjusted_condition(row: Mapping[str, object]) -> float | None:
    raw = _numeric(row, "condition_score")
    if raw is None:
        return None
    if is_sharp_closing_lap(row) and not _is_light_only(row):
        return min(10.0, round(raw + 0.5, 1))
    return raw


def _adjusted_trend(row: Mapping[str, object]) -> float | None:
    raw = _numeric(row, "trend_score")
    if raw is None:
        return None
    if (
        raw < 5.0
        and row_int(row, "breeze_count") >= 2
        and is_sharp_closing_lap(row)
        and row.get("latest_breeze_non_decel") is True
    ):
        return 5.0
    return raw


def _performer(
    row: Mapping[str, object],
    score: float,
    adjusted_cond: float | None,
    adjusted_trend: float | None,
) -> dict[str, object]:
    """上位・下位候補に含めるスコアと最小限の事実を返す。"""

    lap_400_200 = _numeric(row, "lap_400_200_seconds")
    lap_200_0 = _numeric(row, "lap_200_0_seconds")
    _, lap_profile = lap_acceleration_profile(lap_400_200, lap_200_0)
    valid_count = row_int(row, "valid_four_furlongs_count")
    breeze_count = row_int(row, "breeze_count")
    sharp_breeze_count = row_int(row, "sharp_breeze_count")
    return {
        "horse_number": parse_horse_number_int(row.get("horse_number")),
        "horse_name": clean_whitespace(row.get("horse_name")) or "",
        "ketto_toroku_bango": str(row.get("horse_id") or ""),
        "combined_score": round(score, 2),
        "raw_condition_score": adjusted_cond,
        "trend_score": adjusted_trend,
        "valid_four_furlongs_count": valid_count,
        "breeze_count": breeze_count,
        "sharp_breeze_count": sharp_breeze_count,
        "volume_tier": classify_volume_tier(valid_count, breeze_count, sharp_breeze_count),
        "best_4f_seconds": _numeric(row, "best_4f_seconds"),
        "best_breeze_4f_seconds": _numeric(row, "best_breeze_4f_seconds"),
        "best_last_1f_seconds": lap_200_0,
        "lap_profile": lap_profile,
    }


def _output(race_code: str, rows: list[Mapping[str, object]], limit: int) -> TrainingConditionSummaryOutput:
    """SQL行からscore分布と候補を構築する。"""

    scored: list[tuple[Mapping[str, object], float, float | None, float | None]] = []
    for row in rows:
        cond = _adjusted_condition(row)
        trend = _adjusted_trend(row)
        score_values = [value for value in (cond, trend) if value is not None]
        if score_values:
            scored.append((row, sum(score_values) / len(score_values), cond, trend))
    scores = [score for _, score, _, _ in scored]
    ordered = sorted(scored, key=lambda pair: (-pair[1], _number_sort(pair[0])))
    eligible_high = [entry for entry in ordered if not _is_light_only(entry[0])]
    high_cap = limit if limit != 100 else 5
    high = [_performer(row, score, cond, trend) for row, score, cond, trend in eligible_high if score >= 6.0][
        :high_cap
    ]
    if not high and eligible_high:
        high = [_performer(row, score, cond, trend) for row, score, cond, trend in eligible_high[: min(limit, 3)]]
    low = [
        _performer(row, score, cond, trend)
        for row, score, cond, trend in sorted(scored, key=lambda pair: (pair[1], _number_sort(pair[0])))
        if score <= 4.0
    ][: min(limit, 5)]
    ranked = [_performer(row, score, cond, trend) for row, score, cond, trend in ordered[:limit]]
    return TrainingConditionSummaryOutput(
        race_code=race_code,
        average_score=round(mean(scores), 1) if scores else None,
        highest_score=round(max(scores), 2) if scores else None,
        lowest_score=round(min(scores), 2) if scores else None,
        distribution={
            "score_8_10": sum(score >= 8.0 for score in scores),
            "score_6_7": sum(6.0 <= score < 8.0 for score in scores),
            "score_4_5": sum(4.0 <= score < 6.0 for score in scores),
            "score_0_3": sum(score < 4.0 for score in scores),
            "scored_entries": len(scores),
        },
        high_performers=high,
        low_performers=low,
        ranked_entries=ranked,
        selection={
            "score_field": "combined_score",
            "high_performers_rule": "combined_score_gte_6_or_top_entries",
            "low_performers_rule": "combined_score_lte_4",
            "include_ties": False,
            "requested_limit": limit,
        },
        score_semantics=SUMMARY_SCORE_SEMANTICS,
    )


def build_training_condition_summary_tool(database: JvDataDatabase) -> Callable[..., object]:
    """共有read-only DBを注入したtraining_condition_summary関数を作る。"""

    async def training_condition_summary(race_code: RaceCode, limit: Limit = 100) -> TrainingConditionSummaryOutput:
        """対象レースの直前21日combined_score分布と順位候補馬を返す。"""

        bounded_limit = max(1, min(limit, 100))
        rows = await fetch_rows(database, _SQL, {"race_code": race_code, "row_limit": 100})
        return _output(race_code, rows, bounded_limit)

    return training_condition_summary
