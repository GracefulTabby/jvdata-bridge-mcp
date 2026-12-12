"""競走馬の過去走履歴を直接SQLで取得するMCPツール。"""

from __future__ import annotations

from typing import Annotated, Callable

from pydantic import BaseModel, ConfigDict, Field

from jvdata_bridge_mcp.database import JvDataDatabase
from jvdata_bridge_mcp.tools._race_boundary import RaceBoundary, RaceCode, before_boundary_sql, resolve_race_boundary
from jvdata_bridge_mcp.tools._result_policy import ResultScope, include_provisional
from jvdata_bridge_mcp.tools._runtime import fetch_rows
from jvdata_bridge_mcp.tools._text import clean_person_name, clean_whitespace
from jvdata_bridge_mcp.tools.pace._normalization import normalized_running_style_sql
from jvdata_bridge_mcp.tools.race._class_facts import class_join_sql

HorseName = Annotated[str, Field(description="競走馬名による検索条件")]
KettoTorokuBango = Annotated[str, Field(description="競走馬の血統登録番号")]
Limit = Annotated[int, Field(description="返却する最大件数")]


class HorseRaceHistoryItem(BaseModel):
    """競走馬の過去走履歴1件。"""

    model_config = ConfigDict(extra="forbid")

    horse_id: str = Field(description="競走馬ID")
    horse_name: str | None = Field(default=None, description="馬名")
    race_id: str = Field(description="レースコード")
    race_date: str | None = Field(default=None, description="開催日")
    racecourse_code: str | None = Field(default=None, description="競馬場コード")
    racecourse_name: str | None = Field(default=None, description="競馬場名")
    race_number: int | None = Field(default=None, description="レース番号")
    race_name: str | None = Field(default=None, description="レース名")
    class_name: str | None = Field(default=None, description="競走条件クラス名")
    grade_code: str | None = Field(default=None, description="グレードコード")
    grade_name: str | None = Field(default=None, description="グレード名")
    distance_meters: int | None = Field(default=None, description="距離。m")
    track_code: str | None = Field(default=None, description="走路コード")
    track_name: str | None = Field(default=None, description="走路名")
    track_condition_name: str | None = Field(default=None, description="馬場状態")
    field_size: int | None = Field(default=None, description="出走頭数")
    frame_number: int | None = Field(default=None, description="枠番")
    horse_number: int | None = Field(default=None, description="馬番")
    jockey_name: str | None = Field(default=None, description="騎手名")
    assigned_weight_kg: float | None = Field(default=None, description="斤量。kg")
    body_weight_kg: int | None = Field(default=None, description="馬体重。kg")
    body_weight_change_kg: int | None = Field(default=None, description="馬体重増減。kg")
    finish_position: int | None = Field(default=None, description="着順")
    elapsed_seconds: float | None = Field(default=None, description="走破タイム。秒")
    time_difference_seconds: float | None = Field(default=None, description="着差。秒")
    margin_name: str | None = Field(default=None, description="着差表記")
    last_three_furlongs_seconds: float | None = Field(default=None, description="上がり3ハロン。秒")
    pace_first_3f: float | None = Field(default=None, description="レース前半3F。秒")
    pace_last_3f: float | None = Field(default=None, description="レース上がり3F。秒")
    corner_1_position: int | None = Field(default=None, description="1コーナー通過順位")
    corner_2_position: int | None = Field(default=None, description="2コーナー通過順位")
    corner_3_position: int | None = Field(default=None, description="3コーナー通過順位")
    corner_4_position: int | None = Field(default=None, description="4コーナー通過順位")
    final_win_odds: float | None = Field(default=None, description="最終単勝オッズ")
    final_win_popularity: int | None = Field(default=None, description="最終単勝人気")
    running_style_code: str | None = Field(default=None, description="データソースの脚質コード")
    running_style: str = Field(description="正規化脚質")
    result_status_code: str | None = None
    is_complete_result: bool | None = None
    is_final_result: bool | None = None


class AnalyzeHorseRaceHistoryOutput(BaseModel):
    """競走馬の過去走履歴。"""

    boundary: RaceBoundary | None = None
    result_policy: str = "complete"
    history: list[HorseRaceHistoryItem] = Field(description="競走馬のレース履歴")


_NORMALIZED_RUNNING_STYLE = normalized_running_style_sql("h.running_style_code")


_SQL = f"""
WITH recent AS MATERIALIZED (
    SELECT
        h.horse_id,
        h.horse_name,
        h.race_id,
        h.race_date,
        h.venue_code,
        h.venue_name,
        h.race_number,
        h.race_name,
        h.grade_code,
        h.grade_name,
        h.distance_meters,
        h.track_code,
        h.track_name,
        h.horse_number,
        h.finish_position,
        h.elapsed_seconds,
        h.time_difference_seconds,
        h.last_three_furlongs_seconds,
        h.corner_1_position,
        h.corner_2_position,
        h.corner_3_position,
        h.corner_4_position,
        h.final_win_odds,
        h.final_win_popularity,
        h.running_style_code,
        h.is_final_result,
        h.is_complete_result,
        h.result_status_code
    FROM jv_mart.horse_runs AS h
    WHERE h.is_complete_result IS TRUE AND h.is_starter IS TRUE
      AND (h.is_final_result IS TRUE OR (:include_provisional AND h.result_status_code='provisional_complete'))
      AND {before_boundary_sql("h")}
      AND (:horse_name = '' OR h.horse_name ILIKE '%' || :horse_name || '%')
      AND (:ketto_toroku_bango = '' OR h.horse_id = :ketto_toroku_bango)
    ORDER BY h.race_date DESC, h.race_id DESC
    LIMIT :limit
)
SELECT
    h.horse_id,
    h.horse_name,
    h.race_id,
    h.race_date,
    h.venue_code AS racecourse_code,
    h.venue_name AS racecourse_name,
    h.race_number,
    h.race_name,
    hc.class_name,
    h.grade_code,
    h.grade_name,
    h.distance_meters,
    h.track_code,
    h.track_name,
    CASE WHEN h.track_name LIKE '%芝%' THEN pr.turf_condition_name ELSE pr.dirt_condition_name END AS track_condition_name,
    pr.starters AS field_size,
    pc.frame_number,
    h.horse_number,
    pc.jockey_name,
    pc.assigned_weight_kg,
    pc.body_weight_kg,
    pc.body_weight_change_kg,
    h.finish_position,
    h.elapsed_seconds,
    CASE WHEN h.finish_position = 1 THEN 0.0 ELSE h.time_difference_seconds END AS time_difference_seconds,
    m.name AS margin_name,
    h.last_three_furlongs_seconds,
    NULLIF(pr.first_three_furlongs_seconds, 0) AS pace_first_3f,
    NULLIF(pr.last_three_furlongs_seconds, 0) AS pace_last_3f,
    h.corner_1_position,
    h.corner_2_position,
    h.corner_3_position,
    h.corner_4_position,
    h.final_win_odds,
    h.final_win_popularity,
    h.running_style_code,
    {_NORMALIZED_RUNNING_STYLE} AS running_style,
    h.is_final_result,
    h.is_complete_result,
    h.result_status_code
FROM recent AS h
LEFT JOIN jv_data.races AS pr ON pr.race_id = h.race_id
LEFT JOIN LATERAL (
    SELECT c.frame_number, c.jockey_name, c.assigned_weight_kg, c.body_weight_kg, c.body_weight_change_kg, c.horse_age
    FROM jv_mart.race_cards AS c
    WHERE c.race_id = h.race_id AND c.horse_id = h.horse_id
    ORDER BY c.horse_number
    LIMIT 1
) AS pc ON TRUE
{class_join_sql("pr", "hc", "pc.horse_age")}
LEFT JOIN LATERAL (
    SELECT rr.margin_code
    FROM jv_mart.race_results AS rr
    WHERE rr.race_id = h.race_id AND rr.horse_id = h.horse_id
    ORDER BY rr.source_record_id
    LIMIT 1
) AS rr ON TRUE
LEFT JOIN jv_ref.code_2102_margins AS m ON m.code = rr.margin_code
ORDER BY h.race_date DESC, h.race_id DESC
"""


def build_analyze_horse_race_history_tool(database: JvDataDatabase) -> Callable[..., object]:
    """共有read-only DBを注入したanalyze_horse_race_history関数を作る。"""

    async def analyze_horse_race_history(
        horse_name: HorseName = "",
        ketto_toroku_bango: KettoTorokuBango = "",
        limit: Limit = 10,
        race_code: RaceCode = "",
        result_scope: ResultScope = "complete",
    ) -> AnalyzeHorseRaceHistoryOutput:
        """競走馬の過去走履歴を分析する。

        レース日、クラス・馬場状態・頭数・斤量・馬体重増減・騎手・前後3Fペース・上がり・通過順・
        着順・着差を速報・確定の状態付きで新しい順に返す。

        Args:
            horse_name: 競走馬名の部分一致条件。
            ketto_toroku_bango: 血統登録番号。データモデル上のhorse_idも照合する。
            limit: 返却する最大件数。

        Returns:
            対象馬の過去走履歴。
        """

        normalized_name = horse_name.strip()
        normalized_id = ketto_toroku_bango.strip()
        if not normalized_name and not normalized_id:
            raise ValueError("horse_name or ketto_toroku_bango is required")
        boundary = await resolve_race_boundary(database, race_code)
        rows = await fetch_rows(
            database,
            _SQL,
            {
                "horse_name": normalized_name,
                **boundary.parameters(),
                "include_provisional": include_provisional(result_scope),
                "ketto_toroku_bango": normalized_id,
                "limit": max(1, min(limit, 1_000)),
            },
            disable_jit=True,
        )
        cleaned = [
            {
                **row,
                "horse_name": clean_whitespace(row.get("horse_name")),
                "jockey_name": clean_person_name(row.get("jockey_name")),
                "margin_name": clean_whitespace(row.get("margin_name")),
            }
            for row in rows
        ]
        return AnalyzeHorseRaceHistoryOutput(history=cleaned, boundary=boundary, result_policy=result_scope)

    return analyze_horse_race_history
