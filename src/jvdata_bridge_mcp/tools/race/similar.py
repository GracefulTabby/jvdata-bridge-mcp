"""類似レース検索を直接SQLで実行するMCPツール。"""

from __future__ import annotations

from collections import Counter
from typing import Annotated, Callable

from pydantic import BaseModel, ConfigDict, Field

from jvdata_bridge_mcp.database import JvDataDatabase
from jvdata_bridge_mcp.tools._race_boundary import before_target_race_sql
from jvdata_bridge_mcp.tools._runtime import fetch_rows
from jvdata_bridge_mcp.tools._text import clean_sentinel_name, clean_whitespace, relevant_track_condition
from jvdata_bridge_mcp.tools.pace._normalization import normalized_running_style_sql
from jvdata_bridge_mcp.tools.race._class_facts import class_join_sql
from jvdata_bridge_mcp.tools.race.track_condition import build_track_condition_summary_tool

RaceCode = Annotated[str, Field(description="対象レースを識別する16桁のレースコード")]
Limit = Annotated[int, Field(description="返却する最大件数")]
MaxEntryDifference = Annotated[int, Field(description="出走頭数差の許容値")]
SameDistance = Annotated[bool, Field(description="距離が同じレースに限定するか")]
SameGrade = Annotated[bool, Field(description="グレードが同じレースに限定するか")]
SameClass = Annotated[bool, Field(description="競走条件クラス（未勝利・1勝・OP等）が同じレースに限定するか")]
SameTrackCondition = Annotated[bool, Field(description="馬場状態が同じレースに限定するか")]
SameWeather = Annotated[bool, Field(description="天候が同じレースに限定するか")]


class SimilarRaceItem(BaseModel):
    """対象レースと条件が近い過去レースの1件。"""

    model_config = ConfigDict(extra="forbid")

    race_code: str = Field(description="レースコード")
    race_date: str | None = Field(default=None, description="開催日")
    racecourse_code: str | None = Field(default=None, description="競馬場コード")
    racecourse_name: str | None = Field(default=None, description="競馬場名")
    race_number: int | None = Field(default=None, description="レース番号")
    race_name: str | None = Field(default=None, description="レース名")
    class_name: str | None = Field(default=None, description="競走条件クラス名")
    grade_code: str | None = Field(default=None, description="グレードコード")
    grade_name: str | None = Field(default=None, description="グレード名")
    distance: int | None = Field(default=None, description="距離。m")
    track_code: str | None = Field(default=None, description="走路コード")
    track_name: str | None = Field(default=None, description="走路名")
    weather_name: str | None = Field(default=None, description="天候")
    track_condition_name: str | None = Field(default=None, description="対象走路の馬場状態")
    turf_condition_name: str | None = Field(default=None, description="芝馬場状態")
    dirt_condition_name: str | None = Field(default=None, description="ダート馬場状態")
    registered_horses: int | None = Field(default=None, description="登録頭数")
    starters: int | None = Field(default=None, description="出走頭数")
    entry_count_difference: int | None = Field(default=None, description="出走頭数差")
    front_3f: float | None = Field(default=None, description="前半3ハロン。秒")
    back_3f: float | None = Field(default=None, description="後半3ハロン。秒")
    winning_time_seconds: float | None = Field(default=None, description="勝ち馬走破タイム。秒")
    winner_frame_number: int | None = Field(default=None, description="勝ち馬の枠番")
    winner_horse_number: int | None = Field(default=None, description="勝ち馬の馬番")
    winner_horse_name: str | None = Field(default=None, description="勝ち馬名")
    winner_running_style: str | None = Field(default=None, description="勝ち馬の正規化脚質")
    winner_corner_4_position: int | None = Field(default=None, description="勝ち馬の4角通過順位")
    winner_last_3f: float | None = Field(default=None, description="勝ち馬の上がり3F。秒")
    winner_popularity: int | None = Field(default=None, description="勝ち馬の単勝人気")


class SimilarRacesSummary(BaseModel):
    """抽出した類似レース群のペース・勝ち馬傾向サマリー。"""

    model_config = ConfigDict(extra="forbid")

    matched_count: int = 0
    average_winning_seconds: float | None = None
    average_front_3f: float | None = None
    average_back_3f: float | None = None
    winner_style_counts: dict[str, int] = Field(default_factory=dict)
    winner_frame_zone_counts: dict[str, int] = Field(default_factory=dict)


class AnalyzeSimilarRacesOutput(BaseModel):
    """対象レースと条件が近い過去レースの一覧と決着傾向。"""

    summary: SimilarRacesSummary = Field(default_factory=SimilarRacesSummary)
    races: list[SimilarRaceItem] = Field(description="類似レース一覧")


_STYLE_SQL = normalized_running_style_sql("w.running_style_code")

_SQL = f"""
WITH target AS MATERIALIZED (
    SELECT
        r.race_id,
        r.race_date,
        r.venue_code,
        r.track_code,
        r.distance_meters,
        r.grade_code,
        r.registered_horses,
        tcl.class_rank AS target_class_rank,
        tcl.class_name AS target_class_name
    FROM jv_data.races AS r
    {class_join_sql("r", "tcl")}
    WHERE r.race_id = :race_code
), candidate_races AS MATERIALIZED (
    SELECT
        r.race_id,
        r.race_date,
        r.venue_code,
        r.venue_name,
        r.race_number,
        r.race_name,
        r.grade_code,
        r.grade_name,
        r.distance_meters,
        r.track_code,
        r.track_name,
        r.weather_name,
        r.turf_condition_name,
        r.dirt_condition_name,
        r.registered_horses,
        r.starters,
        r.first_three_furlongs_seconds AS front_3f,
        r.last_three_furlongs_seconds AS back_3f,
        t.target_class_rank,
        ABS(
            COALESCE(r.starters, r.registered_horses, 0)
            - COALESCE(t.registered_horses, 0)
        ) AS entry_count_difference
    FROM jv_data.races AS r
    CROSS JOIN target AS t
    WHERE r.race_id <> t.race_id
      AND {before_target_race_sql("r", "t.race_date")}
      AND r.venue_code = t.venue_code
      AND r.track_code = t.track_code
      AND COALESCE(r.starters, 0) > 0
      AND r.is_complete_result IS TRUE
      AND (:max_entry_difference = 0 OR ABS(COALESCE(r.starters, r.registered_horses, 0) - COALESCE(t.registered_horses, 0)) <= :max_entry_difference)
      AND (NOT :same_distance OR r.distance_meters = t.distance_meters)
      AND (NOT :same_grade OR r.grade_code = t.grade_code)
      AND (
          NOT :same_track_condition
          OR CASE WHEN t.track_code LIKE '1%' THEN r.turf_condition_code ELSE r.dirt_condition_code END = :ground_code
      )
      AND (NOT :same_weather OR r.weather_code = :weather_code)
    ORDER BY r.race_date DESC, entry_count_difference
    LIMIT :candidate_pool_limit
), class_filtered AS MATERIALIZED (
    SELECT
        r.*,
        cl.class_name,
        cl.class_rank
    FROM candidate_races AS r
    {class_join_sql("r", "cl")}
    WHERE (
        NOT :same_class
        OR r.target_class_rank IS NULL
        OR cl.class_rank = r.target_class_rank
    )
    ORDER BY r.entry_count_difference, r.race_date DESC
    LIMIT :limit
)
SELECT
    r.race_id AS race_code,
    r.race_date,
    r.venue_code AS racecourse_code,
    r.venue_name AS racecourse_name,
    r.race_number,
    r.race_name,
    r.class_name,
    r.grade_code,
    r.grade_name,
    r.distance_meters AS distance,
    r.track_code,
    r.track_name,
    r.weather_name,
    r.turf_condition_name,
    r.dirt_condition_name,
    r.registered_horses,
    r.starters,
    r.entry_count_difference,
    r.front_3f,
    r.back_3f,
    win.winning_time_seconds,
    win.winner_frame_number,
    win.winner_horse_number,
    win.winner_horse_name,
    win.winner_running_style,
    win.winner_corner_4_position,
    win.winner_last_3f,
    win.winner_popularity
FROM class_filtered AS r
LEFT JOIN LATERAL (
    SELECT
        w.elapsed_seconds AS winning_time_seconds,
        re.frame_number AS winner_frame_number,
        w.horse_number AS winner_horse_number,
        w.horse_name AS winner_horse_name,
        {_STYLE_SQL} AS winner_running_style,
        w.corner_4_position AS winner_corner_4_position,
        w.last_three_furlongs_seconds AS winner_last_3f,
        w.final_win_popularity AS winner_popularity
    FROM jv_mart.horse_runs AS w
    LEFT JOIN jv_data.race_entries AS re
      ON re.race_id = w.race_id AND re.horse_number = w.horse_number
    WHERE w.race_id = r.race_id
      AND w.is_complete_result IS TRUE
      AND w.is_starter IS TRUE
      AND w.is_finisher IS TRUE
      AND w.finish_position = 1
    ORDER BY w.horse_number
    LIMIT 1
) AS win ON TRUE
ORDER BY r.entry_count_difference, r.race_date DESC
"""


def _summarize(races: list[dict[str, object]]) -> SimilarRacesSummary:
    win_times = [float(r["winning_time_seconds"]) for r in races if r.get("winning_time_seconds") is not None]
    fronts = [float(r["front_3f"]) for r in races if r.get("front_3f") is not None]
    backs = [float(r["back_3f"]) for r in races if r.get("back_3f") is not None]
    styles = Counter(str(r["winner_running_style"]) for r in races if r.get("winner_running_style"))
    frame_zones: Counter[str] = Counter()
    for r in races:
        frame = r.get("winner_frame_number")
        if isinstance(frame, int):
            zone = "inner_1_2" if frame <= 2 else "middle_3_6" if frame <= 6 else "outer_7_8"
            frame_zones[zone] += 1
    return SimilarRacesSummary(
        matched_count=len(races),
        average_winning_seconds=round(sum(win_times) / len(win_times), 3) if win_times else None,
        average_front_3f=round(sum(fronts) / len(fronts), 3) if fronts else None,
        average_back_3f=round(sum(backs) / len(backs), 3) if backs else None,
        winner_style_counts=dict(styles),
        winner_frame_zone_counts=dict(frame_zones),
    )


def build_analyze_similar_races_tool(database: JvDataDatabase) -> Callable[..., object]:
    """共有read-only DBを注入したanalyze_similar_races関数を作る。"""

    async def analyze_similar_races(
        race_code: RaceCode,
        limit: Limit = 30,
        max_entry_difference: MaxEntryDifference = 0,
        same_distance: SameDistance = True,
        same_grade: SameGrade = True,
        same_class: SameClass = True,
        same_track_condition: SameTrackCondition = False,
        same_weather: SameWeather = False,
    ) -> AnalyzeSimilarRacesOutput:
        """対象レースと条件が近い過去レースをラップ・勝ち馬傾向付きで検索する。

        距離、グレード、競走条件クラス、馬場状態、天候、出走頭数差を個別に指定して比較し、
        対象レースより前のレースを近さ順に返す。

        Args:
            race_code: 比較基準となるレースコード。
            limit: 返却する最大件数。
            max_entry_difference: 出走頭数差の許容値。0の場合は制限しない。
            same_distance: 距離を一致条件にするか。
            same_grade: グレードを一致条件にするか。
            same_class: 競走条件クラスを一致条件にするか。
            same_track_condition: 馬場状態を一致条件にするか。
            same_weather: 天候を一致条件にするか。

        Returns:
            条件の近い過去レースと勝ち馬サマリー。
        """

        ground_code, weather_code = None, None
        if same_track_condition or same_weather:
            observations = await build_track_condition_summary_tool(database)(race_code)
            condition = observations.conditions[0] if observations.conditions else None
            if condition is None or condition.observation_date != condition.race_date:
                raise ValueError(
                    "same-day weather/ground observation is unavailable; disable the corresponding filter"
                )
            ground_code = (
                condition.turf_condition_code
                if str(condition.track_code).startswith("1")
                else condition.dirt_condition_code
            )
            weather_code = condition.weather_code
            if (same_track_condition and not ground_code) or (same_weather and not weather_code):
                raise ValueError("requested weather/ground filter has no observed value")
        effective_limit = max(1, min(limit, 200))
        pool_limit = max(effective_limit * 10, 200) if same_class else effective_limit
        rows = await fetch_rows(
            database,
            _SQL,
            {
                "race_code": race_code,
                "limit": effective_limit,
                "candidate_pool_limit": pool_limit,
                "max_entry_difference": max(0, max_entry_difference),
                "same_distance": same_distance,
                "same_grade": same_grade,
                "same_class": same_class,
                "same_track_condition": same_track_condition,
                "same_weather": same_weather,
                "ground_code": ground_code,
                "weather_code": weather_code,
            },
            disable_jit=True,
        )
        for row in rows:
            row["track_name"] = clean_whitespace(row.get("track_name"))
            row["weather_name"] = clean_sentinel_name(row.get("weather_name"))
            row["turf_condition_name"] = clean_sentinel_name(row.get("turf_condition_name"))
            row["dirt_condition_name"] = clean_sentinel_name(row.get("dirt_condition_name"))
            row["track_condition_name"] = relevant_track_condition(
                row.get("track_code"), row.get("turf_condition_name"), row.get("dirt_condition_name")
            )
        return AnalyzeSimilarRacesOutput(summary=_summarize(rows), races=rows)

    return analyze_similar_races
