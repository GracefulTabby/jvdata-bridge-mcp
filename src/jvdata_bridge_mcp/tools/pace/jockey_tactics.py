"""騎手戦術とペースの関係を直接SQLで集計するMCPツール。"""

from __future__ import annotations

from typing import Annotated, Callable

from pydantic import BaseModel, ConfigDict, Field

from jvdata_bridge_mcp.database import JvDataDatabase
from jvdata_bridge_mcp.tools._observation_scope import observation_parameters
from jvdata_bridge_mcp.tools._race_boundary import before_target_race_sql
from jvdata_bridge_mcp.tools._runtime import fetch_rows
from jvdata_bridge_mcp.tools._text import clean_person_name, clean_whitespace
from jvdata_bridge_mcp.tools.pace._normalization import normalized_running_style_sql

RaceCode = Annotated[str, Field(description="対象レースを識別する16桁のレースコード")]
ReferenceRaces = Annotated[int, Field(description="参照する過去レース数")]


class JockeyTacticsItem(BaseModel):
    """対象レースの騎手・騎乗馬別戦術傾向1件。"""

    model_config = ConfigDict(extra="forbid")

    horse_number: int = Field(description="騎乗予定馬番")
    horse_name: str | None = Field(default=None, description="騎乗予定馬名")
    jockey_code: str = Field(description="騎手コード")
    jockey_name: str | None = Field(default=None, description="騎手名")
    reference_starts: int = Field(description="参照出走数")
    forward_rides: int = Field(description="前方脚質（逃げ・先行）騎乗数")
    closing_rides: int = Field(description="差し・追込騎乗数")
    forward_rate: float | None = Field(default=None, description="前方脚質率（0〜1）")
    win_rate: float | None = Field(default=None, description="参照期間の勝率（0〜1）")
    top3_rate: float | None = Field(default=None, description="参照期間の複勝率（0〜1）")
    average_first_corner_position: float | None = Field(default=None, description="平均1コーナー順位")
    average_finish_position: float | None = Field(default=None, description="平均着順")


class RacePaceJockeyTacticsOutput(BaseModel):
    """対象レースの騎手別戦術傾向。"""

    result_policy: str = "complete_official_or_provisional; provisional_can_be_revised"

    tactics: list[JockeyTacticsItem] = Field(description="騎手別戦術傾向")


_NORMALIZED_RUNNING_STYLE = normalized_running_style_sql("running_style_code")


_SQL = f"""
WITH race_context AS MATERIALIZED (
    SELECT race_date, scheduled_start_at
    FROM jv_data.races
    WHERE race_id = :race_code
), target_cards AS MATERIALIZED (
    SELECT DISTINCT ON (c.horse_number)
        c.horse_number,
        c.horse_name,
        COALESCE(jc.jockey_after_id, c.jockey_id) AS jockey_id,
        CASE WHEN jc.jockey_after_id IS NOT NULL THEN jc.jockey_after_name ELSE c.jockey_name END AS jockey_name,
        r.race_date
    FROM jv_mart.race_cards AS c
    CROSS JOIN race_context AS r
    LEFT JOIN LATERAL (
        SELECT jockey_after_id, jockey_after_name
        FROM jv_mart.race_changes
        WHERE race_id = c.race_id
          AND horse_number = c.horse_number
          AND source_record_type = 'JC'
          AND jockey_after_id IS NOT NULL
          AND announced_at <= CAST(:analysis_local AS timestamp)
          AND (r.scheduled_start_at IS NULL OR announced_at < r.scheduled_start_at)
        ORDER BY announced_at DESC, artifact_hash DESC
        LIMIT 1
    ) AS jc ON TRUE
    WHERE c.race_id = :race_code
      AND c.horse_number IS NOT NULL
    ORDER BY c.horse_number
), target_jockeys AS MATERIALIZED (
    SELECT DISTINCT ON (jockey_id) jockey_id, race_date
    FROM target_cards
    WHERE jockey_id IS NOT NULL
), history AS MATERIALIZED (
    SELECT
        e.jockey_id,
        rr.running_style_code,
        rr.corner_1_position,
        rr.finish_position,
        ROW_NUMBER() OVER (PARTITION BY e.jockey_id ORDER BY e.race_date DESC, e.race_id DESC) AS rn
    FROM jv_mart.race_cards AS e
    JOIN jv_mart.race_results AS rr
      ON rr.race_date = e.race_date
     AND rr.race_id = e.race_id
     AND rr.horse_number = e.horse_number
     AND rr.horse_id = e.horse_id
    WHERE e.jockey_id = ANY(ARRAY(SELECT jockey_id FROM target_jockeys))
      AND e.race_date >= (SELECT race_date - INTERVAL '365 days' FROM race_context)
      AND {before_target_race_sql("e", "(SELECT race_date FROM race_context)")}
      AND rr.race_date >= (SELECT race_date - INTERVAL '365 days' FROM race_context)
      AND rr.race_date <= (SELECT race_date FROM race_context)
      AND (rr.is_final_result IS TRUE OR rr.result_status_code='provisional_complete')
      AND rr.is_complete_result IS TRUE AND rr.is_starter IS TRUE
), jockey_agg AS (
    SELECT
        jockey_id,
        COUNT(*) AS reference_starts,
        COUNT(*) FILTER (WHERE {_NORMALIZED_RUNNING_STYLE} IN ('front_runner', 'stalker')) AS forward_rides,
        COUNT(*) FILTER (WHERE {_NORMALIZED_RUNNING_STYLE} IN ('closer', 'deep_closer')) AS closing_rides,
        ROUND(COUNT(*) FILTER (WHERE {_NORMALIZED_RUNNING_STYLE} IN ('front_runner', 'stalker'))::numeric / NULLIF(COUNT(*), 0), 4)
            AS forward_rate,
        ROUND(COUNT(*) FILTER (WHERE finish_position = 1)::numeric / NULLIF(COUNT(*), 0), 4) AS win_rate,
        ROUND(COUNT(*) FILTER (WHERE finish_position <= 3)::numeric / NULLIF(COUNT(*), 0), 4) AS top3_rate,
        ROUND(AVG(corner_1_position)::numeric, 2) AS average_first_corner_position,
        ROUND(AVG(finish_position)::numeric, 2) AS average_finish_position
    FROM history
    WHERE rn <= :reference_races
    GROUP BY jockey_id
)
SELECT
    tc.horse_number,
    tc.horse_name,
    tc.jockey_id AS jockey_code,
    tc.jockey_name,
    COALESCE(ja.reference_starts, 0) AS reference_starts,
    COALESCE(ja.forward_rides, 0) AS forward_rides,
    COALESCE(ja.closing_rides, 0) AS closing_rides,
    ja.forward_rate,
    ja.win_rate,
    ja.top3_rate,
    ja.average_first_corner_position,
    ja.average_finish_position
FROM target_cards AS tc
LEFT JOIN jockey_agg AS ja ON ja.jockey_id = tc.jockey_id
WHERE tc.jockey_id IS NOT NULL
ORDER BY tc.horse_number
LIMIT :limit
"""


def build_race_pace_jockey_tactics_tool(database: JvDataDatabase) -> Callable[..., object]:
    """共有read-only DBを注入したrace_pace_jockey_tactics関数を作る。"""

    async def race_pace_jockey_tactics(
        race_code: RaceCode,
        reference_races: ReferenceRaces = 80,
    ) -> RacePaceJockeyTacticsOutput:
        """対象レースの騎手戦術とペース関係を分析する。

        対象レースの騎手変更（JC）反映後の騎手について、指定した直近騎乗数（過去1年以内）の
        前方率・勝率・複勝率・1コーナー平均順位を騎乗馬番付きで集計する。

        Args:
            race_code: 対象レースのレースコード。
            reference_races: 騎手ごとに参照する過去レース数（最大500、既定80）。

        Returns:
            騎手別の戦術傾向。
        """

        obs = observation_parameters(race_code)
        rows = await fetch_rows(
            database,
            _SQL,
            {
                "race_code": race_code,
                "analysis_local": obs["analysis_local"],
                "reference_races": max(1, min(reference_races, 500)),
                "limit": 100,
            },
            disable_jit=True,
        )
        items = [
            JockeyTacticsItem(
                **{
                    **row,
                    "horse_name": clean_whitespace(row.get("horse_name")),
                    "jockey_name": clean_person_name(row.get("jockey_name")),
                }
            )
            for row in rows
        ]
        return RacePaceJockeyTacticsOutput(tactics=items)

    return race_pace_jockey_tactics
