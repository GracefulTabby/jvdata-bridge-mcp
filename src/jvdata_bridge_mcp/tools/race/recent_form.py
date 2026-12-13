"""出走馬の直近成績を直接SQLで取得するMCPツール。"""

from __future__ import annotations

from typing import Annotated, Callable

from pydantic import BaseModel, ConfigDict, Field

from jvdata_bridge_mcp.database import JvDataDatabase
from jvdata_bridge_mcp.tools._race_boundary import before_target_race_sql
from jvdata_bridge_mcp.tools._runtime import fetch_rows
from jvdata_bridge_mcp.tools._text import clean_person_name, clean_whitespace
from jvdata_bridge_mcp.tools.pace._normalization import normalized_running_style_sql
from jvdata_bridge_mcp.tools.race._class_facts import OfficialClassFact, class_join_sql
from jvdata_bridge_mcp.tools.race._laps import (
    classify_lap_regime,
    compute_pci,
    compute_rpci,
    final_furlong_deceleration,
    lap_segment_lengths,
)

RaceCode = Annotated[str, Field(description="対象レースを識別する16桁のレースコード")]
RecentRuns = Annotated[int, Field(description="集計対象にする直近走数")]


class RaceRecentFormItem(BaseModel):
    """対象レース出走馬の直近走1件。"""

    model_config = ConfigDict(extra="forbid")

    horse_number: int | None = Field(default=None, description="馬番")
    horse_id: str = Field(description="競走馬ID")
    horse_name: str | None = Field(default=None, description="馬名")
    recent_race_code: str | None = Field(default=None, description="直近レースコード")
    recent_race_date: str | None = Field(default=None, description="直近レース開催日")
    recent_racecourse_code: str | None = Field(default=None, description="直近競馬場コード")
    recent_racecourse_name: str | None = Field(default=None, description="直近競馬場名")
    recent_race_name: str | None = Field(default=None, description="直近レース名")
    recent_class_name: str | None = Field(
        default=None, description="過去レースの年齢別条件クラス名。グレードはclass_factに分離"
    )
    class_fact: OfficialClassFact | None = None
    fact_id: str | None = None
    track_condition: str | None = None
    horse_age: int | None = None
    assigned_weight_kg: float | None = None
    jockey_id: str | None = None
    jockey_name: str | None = None
    trainer_name: str | None = None
    body_weight_kg: int | None = None
    body_weight_change_kg: int | None = None
    abnormality_code: str | None = None
    is_final_result: bool | None = None
    result_status_code: str | None = None
    is_finisher: bool | None = None
    margin_code: str | None = None
    margin_name: str | None = None
    winner_to_second_margin_seconds: float | None = None
    front_3f: float | None = Field(default=None, description="過去レースの前半3F。秒")
    back_3f: float | None = Field(default=None, description="過去レースの上がり3F。秒")
    rpci: float | None = Field(default=None, description="過去レース全体のRPCI（52超=瞬発力戦、48未満=持続消耗戦）")
    lap_regime: str | None = Field(
        default=None, description="RPCIに基づくラップ構造（sustained_pace / balanced_pace / closing_sprint）"
    )
    final_furlong_deceleration_seconds: float | None = Field(
        default=None, description="ラスト1F減速幅（L1-L2秒。負値=終盤加速ラップ、正値=減速ラップ）"
    )
    race_laps: list[float | None] | None = None
    track_code: str | None = None
    lap_segment_lengths_meters: list[int] | None = None
    lap_source: str = "RA:ハロンタイム; leading_remainder_then_200m_for_flat"
    source_record_id: int | str | None = None
    field_size: int | None = Field(default=None, description="過去レースの公式出走頭数")
    finish_position: int | None = Field(default=None, description="着順")
    elapsed_seconds: float | None = Field(default=None, description="走破タイム。秒")
    time_difference_seconds: float | None = Field(default=None, description="勝馬とのタイム差。秒")
    last_three_furlongs_seconds: float | None = Field(default=None, description="上がり3ハロン。秒")
    last_three_furlongs_rank: int | None = Field(
        default=None, description="過去レース内の完走馬間上がり3ハロン順位（1=最速）"
    )
    pci: float | None = Field(
        default=None, description="当該馬の個体PCI（50超=後半加速瞬発型、50未満=前半負荷持続型）"
    )
    corner_1_position: int | None = Field(default=None, description="1コーナー通過順位")
    corner_2_position: int | None = Field(default=None, description="2コーナー通過順位")
    corner_3_position: int | None = Field(default=None, description="3コーナー通過順位")
    corner_4_position: int | None = Field(default=None, description="4コーナー通過順位")
    final_win_odds: float | None = Field(default=None, description="最終単勝オッズ")
    final_win_popularity: int | None = Field(default=None, description="最終単勝人気")
    distance_meters: int | None = Field(default=None, description="距離。m")
    track_name: str | None = Field(default=None, description="走路名")
    running_style_code: str | None = Field(default=None, description="データソースの脚質コード")
    running_style: str = Field(description="正規化脚質")
    run_number: int | None = Field(default=None, description="対象馬内の直近走順位")
    selection_reasons: list[str] = Field(default_factory=list)


class RaceRecentFormFactsOutput(BaseModel):
    """対象レースの出走馬と直近走の事実。"""

    runs: list[RaceRecentFormItem] = Field(description="出走馬別の直近走事実")
    condition_runs: list[RaceRecentFormItem] = Field(
        default_factory=list, description="全収録期間から選んだ条件一致履歴。好走・凡走とも返す"
    )
    condition_history_coverage: dict[str, dict[str, object]] = Field(default_factory=dict)
    condition_history_limit: int = 0
    condition_history_scope: str = "all_stored_complete_JRA_starts_before_target_and_now; provisional_can_be_revised; recent_per_condition; not_positive_only"


_NORMALIZED_RUNNING_STYLE = normalized_running_style_sql("h.running_style_code")


_SQL = f"""
WITH target AS (
    SELECT race_id, race_date, venue_code, track_code, distance_meters
    FROM jv_data.races
    WHERE race_id = :race_code
), target_cards AS MATERIALIZED (
    SELECT DISTINCT ON (c.race_id, c.horse_number)
        c.horse_number, c.horse_id, c.horse_name
    FROM jv_mart.race_cards AS c
    WHERE c.race_id = :race_code
      AND c.horse_number IS NOT NULL

    ORDER BY c.race_id, c.horse_number, c.horse_id
), history_flags AS (
    SELECT c.horse_number AS target_horse_number, c.horse_name AS target_horse_name, h.*,
        CASE WHEN left(t.track_code,1) IN ('1','2') THEN left(h.track_code,1) = left(t.track_code,1)
             ELSE left(h.track_code,1) NOT IN ('1','2') END AS same_surface,
        h.distance_meters = t.distance_meters AS same_distance,
        h.venue_code = t.venue_code AND h.track_code = t.track_code AND h.distance_meters = t.distance_meters AS same_course_distance
    FROM target t
    JOIN target_cards c ON TRUE
    JOIN jv_mart.horse_runs h ON h.horse_id = c.horse_id
      AND {before_target_race_sql("h", "t.race_date")}
      AND (h.is_final_result IS TRUE OR h.result_status_code='provisional_complete') AND h.is_complete_result IS TRUE AND h.is_starter IS TRUE
      AND h.venue_code BETWEEN '01' AND '10'
    WHERE h.horse_id = ANY(ARRAY(SELECT horse_id FROM target_cards))
), ranked_history AS (
    SELECT h.*,
        ROW_NUMBER() OVER (PARTITION BY horse_id ORDER BY race_date DESC, race_id DESC) AS run_number,
        ROW_NUMBER() OVER (PARTITION BY horse_id, same_surface ORDER BY race_date DESC, race_id DESC) AS surface_rank,
        ROW_NUMBER() OVER (PARTITION BY horse_id, same_surface AND same_distance ORDER BY race_date DESC, race_id DESC) AS distance_rank,
        ROW_NUMBER() OVER (PARTITION BY horse_id, same_course_distance ORDER BY race_date DESC, race_id DESC) AS course_rank,
        jsonb_build_object('all_stored_runs_searched', TRUE, 'stored_jra_starts', COUNT(*) OVER w,
            'same_surface_starts', COUNT(*) FILTER (WHERE same_surface) OVER w,
            'same_surface_distance_starts', COUNT(*) FILTER (WHERE same_surface AND same_distance) OVER w,
            'same_course_distance_starts', COUNT(*) FILTER (WHERE same_course_distance) OVER w,
            'evidence_start_date', MIN(race_date) OVER w, 'evidence_end_date', MAX(race_date) OVER w,
            'outside_jra_history', 'unknown') AS condition_coverage
    FROM history_flags h WINDOW w AS (PARTITION BY horse_id)
), selected_runs AS MATERIALIZED (
    SELECT * FROM ranked_history WHERE run_number <= :recent_runs OR (:condition_runs > 0 AND
        ((same_surface AND surface_rank <= :condition_runs) OR
         (same_surface AND same_distance AND distance_rank <= :condition_runs) OR
         (same_course_distance AND course_rank <= :condition_runs)))
), selected_race_ids AS MATERIALIZED (
    SELECT DISTINCT race_id FROM selected_runs
), selected_races AS MATERIALIZED (
    SELECT pr.*
    FROM jv_data.races AS pr
    WHERE pr.race_id = ANY(ARRAY(SELECT race_id FROM selected_race_ids))
), selected_cards AS MATERIALIZED (
    SELECT DISTINCT ON (c.race_id, c.horse_id)
        c.race_id, c.horse_id, c.horse_age, c.assigned_weight_kg, c.jockey_id, c.jockey_name,
        c.trainer_name, c.body_weight_kg, c.body_weight_change_kg
    FROM jv_mart.race_cards AS c
    WHERE c.race_id = ANY(ARRAY(SELECT race_id FROM selected_race_ids))
    ORDER BY c.race_id, c.horse_id, c.horse_number
), selected_results_dedup AS MATERIALIZED (
    SELECT DISTINCT ON (r.race_id, r.horse_id)
        r.race_id, r.horse_id, r.margin_code, r.source_record_id, r.is_starter, r.is_finisher,
        r.last_three_furlongs_seconds
    FROM jv_mart.race_results AS r
    WHERE r.race_id = ANY(ARRAY(SELECT race_id FROM selected_race_ids))
      AND (r.is_final_result IS TRUE OR r.result_status_code = 'provisional_complete')
      AND r.is_complete_result IS TRUE
    ORDER BY r.race_id, r.horse_id, r.source_record_id
), selected_results AS MATERIALIZED (
    SELECT
        r.race_id, r.horse_id, r.margin_code, r.source_record_id, r.is_finisher,
        CASE
            WHEN r.is_starter IS TRUE AND r.is_finisher IS TRUE AND r.last_three_furlongs_seconds > 0 THEN
                RANK() OVER (
                    PARTITION BY r.race_id
                    ORDER BY CASE
                        WHEN r.is_starter IS TRUE AND r.is_finisher IS TRUE AND r.last_three_furlongs_seconds > 0
                        THEN r.last_three_furlongs_seconds
                    END ASC NULLS LAST
                )::int
        END AS last_three_furlongs_rank
    FROM selected_results_dedup AS r
), selected_seconds AS MATERIALIZED (
    SELECT r.race_id, MIN(r.elapsed_seconds) AS elapsed_seconds
    FROM jv_mart.race_results AS r
    WHERE r.race_id = ANY(ARRAY(SELECT race_id FROM selected_race_ids))
      AND r.finish_position = 2
      AND (r.is_final_result IS TRUE OR r.result_status_code = 'provisional_complete')
      AND r.is_complete_result IS TRUE
      AND r.is_finisher IS TRUE
    GROUP BY r.race_id
), selected_laps AS MATERIALIZED (
    SELECT l.race_id, array_agg(l.lap_seconds ORDER BY l.lap_number) AS values
    FROM jv_data.race_laps AS l
    WHERE l.race_id = ANY(ARRAY(SELECT race_id FROM selected_race_ids))
    GROUP BY l.race_id
), ranked_runs AS (
    SELECT
        h.target_horse_number AS horse_number,
        h.horse_id,
        h.target_horse_name AS horse_name,
        h.race_id AS recent_race_code,
        h.race_date AS recent_race_date,
        h.venue_code AS recent_racecourse_code,
        h.venue_name AS recent_racecourse_name,
        h.race_name AS recent_race_name,
        history_class.class_name AS recent_class_name,
        history_class.class_fact,
        'jra-run:' || h.race_id || ':' || h.horse_id AS fact_id,
        CASE WHEN h.track_name LIKE '%芝%' THEN pr.turf_condition_name ELSE pr.dirt_condition_name END AS track_condition,
        pc.horse_age, pc.assigned_weight_kg, pc.jockey_id, pc.jockey_name, pc.trainer_name,
        pc.body_weight_kg, pc.body_weight_change_kg,
        h.abnormality_code, h.is_finisher, h.is_final_result, h.result_status_code, rr.margin_code, m.name AS margin_name,
        rr.source_record_id,
        CASE WHEN h.finish_position = 1 AND rr.is_finisher IS TRUE
             THEN second.elapsed_seconds - h.elapsed_seconds END AS winner_to_second_margin_seconds,
        NULLIF(pr.first_three_furlongs_seconds, 0) AS front_3f,
        NULLIF(pr.last_three_furlongs_seconds, 0) AS back_3f,
        lap.values AS race_laps, pr.track_code,
        pr.starters AS field_size,
        h.finish_position,
        h.elapsed_seconds,
        CASE WHEN h.finish_position = 1 THEN 0.0 ELSE h.time_difference_seconds END AS time_difference_seconds,
        h.last_three_furlongs_seconds,
        rr.last_three_furlongs_rank,
        h.corner_1_position,
        h.corner_2_position,
        h.corner_3_position,
        h.corner_4_position,
        h.final_win_odds,
        h.final_win_popularity,
        h.distance_meters,
        h.track_name,
        h.running_style_code,
        {_NORMALIZED_RUNNING_STYLE} AS running_style,
        h.run_number,
        h.condition_coverage,
        array_remove(ARRAY[CASE WHEN h.run_number <= :recent_runs THEN 'recent' END,
            CASE WHEN :condition_runs > 0 AND h.same_surface AND h.surface_rank <= :condition_runs THEN 'same_surface' END,
            CASE WHEN :condition_runs > 0 AND h.same_surface AND h.same_distance AND h.distance_rank <= :condition_runs THEN 'same_surface_distance' END,
            CASE WHEN :condition_runs > 0 AND h.same_course_distance AND h.course_rank <= :condition_runs THEN 'same_course_distance' END], NULL) AS selection_reasons
    FROM selected_runs h
    LEFT JOIN selected_races AS pr ON pr.race_id = h.race_id
    LEFT JOIN selected_cards AS pc ON pc.race_id = h.race_id AND pc.horse_id = h.horse_id
    {class_join_sql("pr", "history_class", "pc.horse_age")}
    LEFT JOIN selected_results AS rr ON rr.race_id = h.race_id AND rr.horse_id = h.horse_id
    LEFT JOIN jv_ref.code_2102_margins m ON m.code = rr.margin_code
    LEFT JOIN selected_seconds AS second ON second.race_id = h.race_id
    LEFT JOIN selected_laps AS lap ON lap.race_id = h.race_id
)
SELECT *
FROM ranked_runs
ORDER BY horse_number, run_number
LIMIT :limit
"""


def build_race_recent_form_facts_tool(database: JvDataDatabase) -> Callable[..., object]:
    """共有read-only DBを注入したrace_recent_form_facts関数を作る。"""

    async def race_recent_form_facts(
        race_code: RaceCode,
        recent_runs: RecentRuns = 5,
        condition_runs: Annotated[
            int, Field(ge=0, le=20, description="全経歴の材質・距離・同場同走路一致から各条件の直近N件。0は取得しない")
        ] = 0,
    ) -> RaceRecentFormFactsOutput:
        """対象レースの出走馬について直近成績の事実を取得する。

        出走馬ごとに、対象レースより前の確定結果を新しい順で取得する。
        評価や推論は行わず、過去5走を標準に、クラス、頭数、着順、
        勝馬とのタイム差、上がり、コーナー通過順位、人気、距離、走路、脚質を返す。

        Args:
            race_code: 対象レースを識別するレースコード。
            recent_runs: 馬ごとに取得する直近走数。
            condition_runs: 全収録JRA歴から材質・材質と距離・同コース距離の各条件の直近N件。
                好走と凡走をともに返す。0は条件履歴を省略する。

        Returns:
            出走馬別の直近走事実。
        """

        bounded = max(1, min(recent_runs, 20))
        if not 0 <= condition_runs <= 20:
            raise ValueError("condition_runs must be 0–20")
        rows = await fetch_rows(
            database,
            _SQL,
            {"race_code": race_code, "recent_runs": bounded, "condition_runs": condition_runs, "limit": 10_000},
        )
        if len(rows) >= 10_000:
            raise ValueError("recent/condition history exceeded explicit row guard; request fewer condition_runs")
        coverage = {}
        for row in rows:
            row["horse_name"] = clean_whitespace(row.get("horse_name"))
            row["recent_racecourse_name"] = clean_whitespace(row.get("recent_racecourse_name"))
            row["recent_race_name"] = clean_whitespace(row.get("recent_race_name"))
            row["jockey_name"] = clean_person_name(row.get("jockey_name"))
            row["trainer_name"] = clean_person_name(row.get("trainer_name"))
            row["margin_name"] = clean_whitespace(row.get("margin_name"))
            coverage[str(row["horse_number"])] = row.pop("condition_coverage", {})
            lengths = lap_segment_lengths(row.get("distance_meters"), row.get("track_code"))
            laps_raw = row.get("race_laps") or []
            row["lap_segment_lengths_meters"] = lengths if lengths and len(laps_raw) == len(lengths) else None
            dist_m = int(row["distance_meters"]) if row.get("distance_meters") is not None else None
            t_code = str(row["track_code"]) if row.get("track_code") is not None else None
            back_3f_val = float(row["back_3f"]) if row.get("back_3f") is not None else None
            elapsed_val = float(row["elapsed_seconds"]) if row.get("elapsed_seconds") is not None else None
            l3f_val = (
                float(row["last_three_furlongs_seconds"])
                if row.get("last_three_furlongs_seconds") is not None
                else None
            )
            rpci_val = compute_rpci(dist_m, t_code, laps_raw, back_3f_seconds=back_3f_val)
            row["rpci"] = rpci_val
            row["lap_regime"] = classify_lap_regime(rpci_val)
            row["final_furlong_deceleration_seconds"] = final_furlong_deceleration(dist_m, t_code, laps_raw)
            row["pci"] = compute_pci(dist_m, elapsed_val, l3f_val, t_code) if row.get("is_finisher") is True else None
        return RaceRecentFormFactsOutput(
            runs=[r for r in rows if r["run_number"] <= bounded],
            condition_runs=[r for r in rows if any(x != "recent" for x in r.get("selection_reasons", []))],
            condition_history_coverage=coverage if condition_runs else {},
            condition_history_limit=condition_runs,
        )

    return race_recent_form_facts
