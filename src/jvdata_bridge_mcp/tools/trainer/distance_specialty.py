"""調教師の厳密な4区分距離帯・走路別成績を直接SQLで集計するMCPツール。"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field

from jvdata_bridge_mcp.database import JvDataDatabase
from jvdata_bridge_mcp.tools._people import PeriodLiteral, person_period
from jvdata_bridge_mcp.tools._race_boundary import (
    RaceBoundary,
    RaceCode,
    before_boundary_sql,
    period_dates,
    resolve_race_boundary,
)
from jvdata_bridge_mcp.tools._runtime import fetch_rows
from jvdata_bridge_mcp.tools._text import clean_person_name

DistanceCategory = Annotated[
    Literal["短距離", "マイル", "中距離", "長距離", "all"],
    Field(description="距離区分（短距離<=1400m / マイル1401-1800m / 中距離1801-2200m / 長距離>=2201m / all）"),
]
TrackType = Annotated[Literal["芝", "ダート"], Field(description="走路種別（芝 または ダート）")]
TrainerCode = Annotated[str, Field(description="調教師コード")]

_TRACK_TYPE_TO_SURFACE_CODE = {
    "芝": "turf",
    "ダート": "dirt",
}
_DISTANCE_CATEGORY_SPECS: dict[str, tuple[str, int, int]] = {
    "短距離": ("1400_or_less", 0, 1400),
    "マイル": ("1401_1800", 1401, 1800),
    "中距離": ("1801_2200", 1801, 2200),
    "長距離": ("2201_or_more", 2201, 0),
}


class TrainerDistanceSpecialtyItem(BaseModel):
    """調教師の距離・走路別成績1件。"""

    model_config = ConfigDict(extra="forbid")

    trainer_code: str = Field(description="調教師コード")
    trainer_name: str | None = Field(default=None, description="調教師名")
    distance_category: str | None = Field(default=None, description="距離区分名")
    distance_band_code: str | None = Field(default=None, description="距離帯コード")
    track_type: str | None = Field(default=None, description="走路種別")
    provisional_starts: int = 0
    starts: int = Field(description="出走数")
    wins: int = Field(description="勝利数")
    top3_finishes: int = Field(description="3着以内数")
    win_rate: float | None = Field(default=None, description="勝率（0〜1）")
    top3_rate: float | None = Field(default=None, description="複勝率（0〜1）")
    flat_prize_money_yen: int | None = Field(default=None, description="平地賞金。円")


class AnalyzeTrainerDistanceSpecialtyOutput(BaseModel):
    """調教師の距離・走路別成績。"""

    aggregation_scope: str = "complete_stored_JRA_runs_exact_4_distance_bands; provisional_can_be_revised"
    period: str = "career"
    boundary: RaceBoundary | None = None
    specialties: list[TrainerDistanceSpecialtyItem] = Field(description="距離・走路別調教師成績")


_SQL = f"""
WITH matched_cards AS MATERIALIZED (
    SELECT
        c.race_id,
        c.horse_number,
        c.horse_id,
        c.trainer_name,
        c.distance_meters
    FROM jv_mart.race_cards AS c
    WHERE c.trainer_id = :trainer_code
      AND c.race_date >= CAST(:start_date AS date) AND c.race_date < CAST(:end_date AS date)
      AND {before_boundary_sql("c")}
      AND c.venue_code BETWEEN '01' AND '10'
      AND c.distance_meters IS NOT NULL
      AND CASE
              WHEN c.track_name LIKE '%障害%' THEN 'jump'
              WHEN c.track_name LIKE '%芝%' THEN 'turf'
              ELSE 'dirt'
          END = :surface_code
), runs AS MATERIALIZED (
    SELECT DISTINCT ON (r.race_id, r.horse_id)
        r.race_id,
        r.finish_position,
        r.prize_money_yen,
        r.is_final_result,
        r.distance_meters,
        c.trainer_name,
        CASE
            WHEN r.distance_meters <= 1400 THEN '短距離'
            WHEN r.distance_meters <= 1800 THEN 'マイル'
            WHEN r.distance_meters <= 2200 THEN '中距離'
            ELSE '長距離'
        END AS distance_category
    FROM matched_cards AS c
    JOIN jv_mart.race_results AS r
      ON r.race_id = c.race_id
     AND r.horse_number = c.horse_number
     AND r.horse_id = c.horse_id
    WHERE r.race_id = ANY(ARRAY(SELECT DISTINCT race_id FROM matched_cards))
      AND r.race_date >= CAST(:start_date AS date) AND r.race_date < CAST(:end_date AS date)
      AND {before_boundary_sql("r")}
      AND (r.is_final_result IS TRUE OR r.result_status_code = 'provisional_complete')
      AND r.is_complete_result IS TRUE
      AND r.is_starter IS TRUE
      AND r.venue_code BETWEEN '01' AND '10'
      AND r.distance_meters IS NOT NULL
      AND CASE
              WHEN r.track_name LIKE '%障害%' THEN 'jump'
              WHEN r.track_name LIKE '%芝%' THEN 'turf'
              ELSE 'dirt'
          END = :surface_code
    ORDER BY r.race_id, r.horse_id
)
SELECT
    :trainer_code AS trainer_code,
    COALESCE(MAX(trainer_name), (SELECT trainer_name FROM jv_mart.trainers WHERE trainer_id = :trainer_code LIMIT 1))
        AS trainer_name,
    distance_category,
    :surface_code AS track_type,
    COUNT(*) FILTER (WHERE is_final_result IS FALSE) AS provisional_starts,
    COUNT(*) AS starts,
    COUNT(*) FILTER (WHERE finish_position = 1) AS wins,
    COUNT(*) FILTER (WHERE finish_position BETWEEN 1 AND 3) AS top3_finishes,
    SUM(prize_money_yen) AS flat_prize_money_yen
FROM runs
WHERE (:distance_category = 'all' OR distance_category = :distance_category)
GROUP BY distance_category
ORDER BY CASE distance_category WHEN '短距離' THEN 1 WHEN 'マイル' THEN 2 WHEN '中距離' THEN 3 ELSE 4 END
LIMIT :limit
"""


def build_analyze_trainer_distance_specialty_tool(database: JvDataDatabase) -> Callable[..., object]:
    """共有read-only DBを注入したanalyze_trainer_distance_specialty関数を作る。"""

    async def analyze_trainer_distance_specialty(
        distance_category: DistanceCategory,
        track_type: TrackType,
        trainer_code: TrainerCode,
        period: Annotated[PeriodLiteral, Field(description="career / current_year / previous_year")] = "career",
        race_code: RaceCode = "",
    ) -> AnalyzeTrainerDistanceSpecialtyOutput:
        """調教師の厳密な4区分距離帯・走路別成績を分析する。

        短距離(<=1400m)・マイル(1401-1800m)・中距離(1801-2200m)・長距離(>=2201m)を
        混同せずに集計し、all指定時は全4区分を並べて返す。

        Args:
            distance_category: 距離区分（短距離/マイル/中距離/長距離/all）。
            track_type: 走路種別（芝/ダート）。
            trainer_code: 調教師コード。
            period: career / current_year / previous_year。
            race_code: 境界基準のレースコード。

        Returns:
            調教師の条件別成績。
        """

        normalized_track = str(track_type).strip()
        normalized_category = str(distance_category).strip()
        try:
            surface = _TRACK_TYPE_TO_SURFACE_CODE[normalized_track]
        except KeyError as exc:
            raise ValueError("track_type must be one of: 芝, ダート") from exc
        if normalized_category != "all" and normalized_category not in _DISTANCE_CATEGORY_SPECS:
            raise ValueError("distance_category must be one of: 短距離, マイル, 中距離, 長距離, all")

        person_period(period)
        boundary = await resolve_race_boundary(database, race_code)
        ref_date = date.fromisoformat(boundary.race_date or boundary.analysis_at[:10])
        start, end = period_dates(ref_date, period)
        code = trainer_code.strip()
        rows = await fetch_rows(
            database,
            _SQL,
            {
                "trainer_code": code,
                "surface_code": surface,
                "distance_category": normalized_category,
                "start_date": start,
                "end_date": end,
                "limit": 100,
                **boundary.parameters(),
            },
            disable_jit=True,
        )
        items: list[TrainerDistanceSpecialtyItem] = []
        for row in rows:
            cat = str(row.get("distance_category") or normalized_category)
            suffix = _DISTANCE_CATEGORY_SPECS[cat][0]
            starts = int(row.get("starts") or 0)
            wins = int(row.get("wins") or 0)
            top3 = int(row.get("top3_finishes") or 0)
            items.append(
                TrainerDistanceSpecialtyItem(
                    trainer_code=code,
                    trainer_name=clean_person_name(row.get("trainer_name")),
                    distance_category=cat,
                    distance_band_code=f"{surface}_{suffix}",
                    track_type=surface,
                    provisional_starts=int(row.get("provisional_starts") or 0),
                    starts=starts,
                    wins=wins,
                    top3_finishes=top3,
                    win_rate=round(wins / starts, 4) if starts else None,
                    top3_rate=round(top3 / starts, 4) if starts else None,
                    flat_prize_money_yen=(
                        int(row["flat_prize_money_yen"]) if row.get("flat_prize_money_yen") is not None else None
                    ),
                )
            )
        return AnalyzeTrainerDistanceSpecialtyOutput(
            specialties=items,
            period=period,
            boundary=boundary,
        )

    return analyze_trainer_distance_specialty
