"""想定ペースの恩恵候補を、対象日前の確定履歴から抽出するMCPツール。"""

from __future__ import annotations

from typing import Annotated, Callable

from pydantic import BaseModel, ConfigDict, Field

from jvdata_bridge_mcp.database import JvDataDatabase
from jvdata_bridge_mcp.tools._observation_scope import observation_parameters
from jvdata_bridge_mcp.tools._race_boundary import before_target_race_sql
from jvdata_bridge_mcp.tools._runtime import fetch_rows
from jvdata_bridge_mcp.tools._text import clean_person_name, clean_whitespace
from jvdata_bridge_mcp.tools.pace._normalization import normalized_running_style_sql
from jvdata_bridge_mcp.tools.race._laps import classify_lap_regime

RaceCode = Annotated[str, Field(description="対象レースを識別する16桁のレースコード")]

_STYLE_LABELS = {
    "front_runner": "逃げ",
    "stalker": "先行",
    "closer": "差し",
    "deep_closer": "追込",
    "unknown": "不明",
}


class PaceBeneficiaryItem(BaseModel):
    """脚質から見た展開恩恵候補。"""

    model_config = ConfigDict(extra="forbid")

    horse_number: int = Field(description="馬番（1〜18）")
    horse_name: str = Field(default="", description="馬名")
    main_style: str = Field(
        default="unknown", description="主な脚質（front_runner/stalker/closer/deep_closer/unknown）"
    )
    main_style_label: str = Field(default="不明", description="主な脚質の日本語ラベル")
    average_positions_gained: float | None = Field(
        default=None,
        description="対象日前の確定過去走で、最初に記録されたコーナーから最終コーナーまでに押し上げた平均順位（正の値は順位上昇）",
    )
    average_fourth_corner_position: float | None = Field(
        default=None,
        description="対象日前の確定過去走における4コーナー平均通過順位",
    )
    average_last_three_furlongs: float | None = Field(
        default=None,
        description="対象日前の確定過去走における平均上がり3ハロン（秒）",
    )
    average_pci: float | None = Field(
        default=None,
        description="対象日前の完了平地走における平均PCI（50未満=前傾持続耐性、50超=瞬発型）",
    )
    sustained_pace_starts: int = Field(
        default=0,
        description="対象日前のRPCI 48未満（前傾持続戦）出走数",
    )
    sustained_pace_top3: int = Field(
        default=0,
        description="対象日前のRPCI 48未満（前傾持続戦）3着以内数",
    )
    closing_sprint_starts: int = Field(
        default=0,
        description="対象日前のRPCI 52超（後傾瞬発戦）出走数",
    )
    closing_sprint_top3: int = Field(
        default=0,
        description="対象日前のRPCI 52超（後傾瞬発戦）3着以内数",
    )
    distance_delta_meters: int | None = Field(
        default=None,
        description="直近確定走からの距離増減。m",
    )
    tactical_fit_tags: list[str] = Field(
        default_factory=list,
        description="距離短縮ショック・ラップ帯実績・先行負荷に関する構造タグ",
    )


class JockeyPositionSpecialist(BaseModel):
    """位置取りの安定度から見た騎手・騎乗馬。"""

    model_config = ConfigDict(extra="forbid")

    horse_number: int = Field(description="馬番（1〜18）")
    horse_name: str = Field(default="", description="馬名")
    jockey_code: str | None = Field(default=None, description="騎手コード")
    jockey_name: str | None = Field(default=None, description="騎手名")
    position_stability: float | None = Field(
        default=None,
        description="1コーナーと4コーナーの通過順位の相関係数（-1〜1。高いほど位置取りが安定）",
    )
    position_stability_label: str | None = Field(default=None, description="位置取りの安定性評価")
    average_positions_gained: float | None = Field(
        default=None,
        description="対象日前の確定過去走で、最初に記録されたコーナーから最終コーナーまでに押し上げた平均順位（正の値は順位上昇）",
    )


class UncertainStyleHorse(BaseModel):
    """脚質履歴が十分でない出走馬。"""

    model_config = ConfigDict(extra="forbid")

    horse_number: int = Field(description="馬番（1〜18）")
    horse_name: str = Field(default="", description="馬名")
    main_style: str = Field(default="unknown", description="判定された主な脚質")
    main_style_label: str = Field(default="不明", description="判定された主な脚質の日本語ラベル")


class RacePaceIdentifyBeneficiariesOutput(BaseModel):
    """脚質・位置取りから見た展開恩恵候補。"""

    result_policy: str = "complete_official_or_provisional; provisional_can_be_revised"

    model_config = ConfigDict(extra="forbid")

    race_code: str = Field(description="対象レースコード")
    race_name: str | None = Field(default=None, description="対象レース名")
    closers: list[PaceBeneficiaryItem] = Field(
        default_factory=list,
        description="差し・追込で恩恵を受けやすい上位候補",
    )
    front_runners: list[PaceBeneficiaryItem] = Field(
        default_factory=list,
        description="逃げ・先行で恩恵を受けやすい上位候補",
    )
    positional_specialists: list[JockeyPositionSpecialist] = Field(
        default_factory=list,
        description="位置取り相関を計算できた騎手のうち、相対的に安定性が高い上位候補",
    )
    uncertain_style_horses: list[UncertainStyleHorse] = Field(
        default_factory=list,
        description="脚質履歴が十分でない出走馬",
    )
    count: int = Field(default=0, description="脚質が判定された展開恩恵候補数")
    course_baseline_rpci: float | None = Field(
        default=None,
        description="同コース過去完了レースの平均RPCI",
    )
    course_lap_regime: str | None = Field(
        default=None,
        description="同コース基準ラップ特性（sustained_pace / balanced_pace / closing_sprint）",
    )
    sustained_pace_beneficiaries: list[PaceBeneficiaryItem] = Field(
        default_factory=list,
        description="前傾持続戦（RPCI<48）で浮上しやすい実績・距離短縮ショック候補",
    )
    closing_sprint_beneficiaries: list[PaceBeneficiaryItem] = Field(
        default_factory=list,
        description="後傾瞬発戦（RPCI>52）で浮上しやすい前残り・瞬発力候補",
    )
    front_pressure_risks: list[PaceBeneficiaryItem] = Field(
        default_factory=list,
        description="先行競り合い時に内枠包まれ・脚消耗リスクを負いやすい候補",
    )


_NORMALIZED_RUNNING_STYLE = normalized_running_style_sql("h.running_style_code")


_SQL = f"""
WITH race_context AS MATERIALIZED (
    SELECT race_date, race_name, scheduled_start_at, venue_code, track_code, distance_meters
    FROM jv_data.races
    WHERE race_id = :race_code
), course_prior_races AS MATERIALIZED (
    SELECT
        r.race_id,
        r.distance_meters,
        r.track_code,
        NULLIF(r.last_three_furlongs_seconds, 0) AS back_3f
    FROM jv_data.races AS r
    CROSS JOIN race_context AS rc
    WHERE r.venue_code = rc.venue_code
      AND r.track_code = rc.track_code
      AND r.distance_meters = rc.distance_meters
      AND {before_target_race_sql("r", "rc.race_date")}
      AND r.is_complete_result IS TRUE
      AND r.starters > 0
      AND r.data_stage_code IN ('4', '5', '6', '7')
    ORDER BY r.race_date DESC, r.race_id DESC
    LIMIT 200
), course_lap_stats AS MATERIALIZED (
    SELECT
        l.race_id,
        SUM(l.lap_seconds)::double precision AS total_lap_seconds,
        COUNT(*)::int AS lap_count
    FROM jv_data.race_laps AS l
    WHERE l.race_id = ANY(ARRAY(SELECT race_id FROM course_prior_races))
      AND l.lap_seconds > 0
    GROUP BY l.race_id
), course_baseline AS MATERIALIZED (
    SELECT
        ROUND(AVG(
            CASE
                WHEN left(cpr.track_code, 1) IN ('1', '2')
                 AND cpr.distance_meters > 600
                 AND cpr.back_3f > 0
                 AND cls.total_lap_seconds > cpr.back_3f
                 AND cls.lap_count = (cpr.distance_meters / 200)
                     + CASE WHEN cpr.distance_meters % 200 > 0 THEN 1 ELSE 0 END
                THEN (((cls.total_lap_seconds - cpr.back_3f) * 600.0 / (cpr.distance_meters - 600))
                      / cpr.back_3f) * 100.0 - 50.0
            END
        )::numeric, 2) AS course_baseline_rpci
    FROM course_prior_races AS cpr
    JOIN course_lap_stats AS cls ON cls.race_id = cpr.race_id
), target AS MATERIALIZED (
    SELECT DISTINCT ON (c.race_id, c.horse_number)
        c.race_id,
        c.horse_number,
        c.frame_number,
        c.horse_id,
        c.horse_name,
        COALESCE(jc.jockey_after_id, c.jockey_id) AS jockey_id,
        CASE WHEN jc.jockey_after_id IS NOT NULL THEN jc.jockey_after_name ELSE c.jockey_name END AS jockey_name,
        r.race_date,
        r.race_name,
        r.distance_meters AS target_distance_meters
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
    ORDER BY c.race_id, c.horse_number, c.horse_id
), eligible_horse_runs AS MATERIALIZED (
    SELECT
        h.*,
        ROW_NUMBER() OVER (PARTITION BY h.horse_id ORDER BY h.race_date DESC, h.race_id DESC) AS history_rank
    FROM jv_mart.horse_runs AS h
    WHERE h.horse_id = ANY(ARRAY(SELECT horse_id FROM target))
      AND {before_target_race_sql("h", "(SELECT race_date FROM race_context)")}
      AND (h.is_final_result IS TRUE OR h.result_status_code='provisional_complete')
      AND h.is_complete_result IS TRUE AND h.is_starter IS TRUE
), recent_horse_runs AS MATERIALIZED (
    SELECT * FROM eligible_horse_runs WHERE history_rank <= 15
), history_lap_stats AS MATERIALIZED (
    SELECT
        l.race_id,
        SUM(l.lap_seconds)::double precision AS total_lap_seconds,
        COUNT(*)::int AS lap_count
    FROM jv_data.race_laps AS l
    WHERE l.race_id = ANY(ARRAY(SELECT DISTINCT race_id FROM recent_horse_runs))
      AND l.lap_seconds > 0
    GROUP BY l.race_id
), history_races AS MATERIALIZED (
    SELECT
        r.race_id,
        CASE
            WHEN left(r.track_code, 1) IN ('1', '2')
             AND r.distance_meters > 600
             AND NULLIF(r.last_three_furlongs_seconds, 0) > 0
             AND hl.total_lap_seconds > r.last_three_furlongs_seconds
             AND hl.lap_count = (r.distance_meters / 200)
                 + CASE WHEN r.distance_meters % 200 > 0 THEN 1 ELSE 0 END
            THEN (((hl.total_lap_seconds - r.last_three_furlongs_seconds) * 600.0 / (r.distance_meters - 600))
                  / r.last_three_furlongs_seconds) * 100.0 - 50.0
        END AS race_rpci
    FROM jv_data.races AS r
    JOIN history_lap_stats AS hl ON hl.race_id = r.race_id
    WHERE r.race_id = ANY(ARRAY(SELECT DISTINCT race_id FROM recent_horse_runs))
), target_jockeys AS MATERIALIZED (
    SELECT jockey_id, MIN(race_date) AS target_date
    FROM target
    WHERE jockey_id IS NOT NULL
    GROUP BY jockey_id
), jockey_runs AS MATERIALIZED (
    SELECT
        e.jockey_id,
        COALESCE(
            rr.corner_1_position,
            rr.corner_2_position,
            rr.corner_3_position,
            rr.corner_4_position
        ) AS first_recorded_corner_position,
        COALESCE(
            rr.corner_4_position,
            rr.corner_3_position,
            rr.corner_2_position,
            rr.corner_1_position
        ) AS last_recorded_corner_position,
        ROW_NUMBER() OVER (
            PARTITION BY e.jockey_id
            ORDER BY e.race_date DESC, e.race_id DESC
        ) AS history_rank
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
), jockey_stats AS (
    SELECT
        jockey_id,
        ROUND(
            AVG(first_recorded_corner_position - last_recorded_corner_position)::numeric,
            2
        ) AS average_positions_gained,
        ROUND(
            CORR(
                first_recorded_corner_position::double precision,
                last_recorded_corner_position::double precision
            )::numeric,
            3
        ) AS position_stability
    FROM jockey_runs
    WHERE history_rank <= 80
      AND first_recorded_corner_position IS NOT NULL
      AND last_recorded_corner_position IS NOT NULL
    GROUP BY jockey_id
)
SELECT
    t.race_id AS race_code,
    t.race_name,
    t.horse_number,
    t.frame_number,
    t.horse_id,
    t.horse_name,
    t.jockey_id,
    t.jockey_name,
    COALESCE(profile.main_style, history.common_running_style, 'unknown') AS main_style,
    history.common_running_style,
    history.starts,
    ROUND(history.average_last_three_furlongs::numeric, 2) AS average_last_three_furlongs,
    ROUND(history.average_first_corner_position::numeric, 2) AS average_first_corner_position,
    ROUND(history.average_fourth_corner_position::numeric, 2) AS average_fourth_corner_position,
    ROUND(history.average_positions_gained::numeric, 2) AS average_positions_gained,
    ROUND(history.position_deviation::numeric, 2) AS position_deviation,
    ROUND(history.average_pci::numeric, 2) AS average_pci,
    COALESCE(history.sustained_pace_starts, 0) AS sustained_pace_starts,
    COALESCE(history.sustained_pace_top3, 0) AS sustained_pace_top3,
    COALESCE(history.closing_sprint_starts, 0) AS closing_sprint_starts,
    COALESCE(history.closing_sprint_top3, 0) AS closing_sprint_top3,
    CASE
        WHEN t.target_distance_meters IS NOT NULL AND history.prior_distance_meters IS NOT NULL
        THEN t.target_distance_meters - history.prior_distance_meters
    END AS distance_delta_meters,
    (SELECT course_baseline_rpci FROM course_baseline) AS course_baseline_rpci,
    jockey_stats.average_positions_gained AS jockey_average_positions_gained,
    jockey_stats.position_stability AS jockey_position_stability
FROM target AS t
LEFT JOIN LATERAL (
    SELECT
        CASE
            WHEN COALESCE(e.registered_race_count, 0) > 0 THEN CASE
                WHEN COALESCE(e.front_runner_count, 0) >= GREATEST(
                    COALESCE(e.stalker_count, 0),
                    COALESCE(e.closer_count, 0),
                    COALESCE(e.deep_closer_count, 0)
                ) THEN 'front_runner'
                WHEN COALESCE(e.stalker_count, 0) >= GREATEST(
                    COALESCE(e.closer_count, 0),
                    COALESCE(e.deep_closer_count, 0)
                ) THEN 'stalker'
                WHEN COALESCE(e.closer_count, 0) >= COALESCE(e.deep_closer_count, 0)
                    THEN 'closer'
                ELSE 'deep_closer'
            END
        END AS main_style
    FROM jv_mart.entry_performances AS e
    WHERE e.race_id = t.race_id
      AND e.horse_id = t.horse_id
    ORDER BY e.source_sequence DESC NULLS LAST
    LIMIT 1
) AS profile ON TRUE
LEFT JOIN LATERAL (
    SELECT
        MODE() WITHIN GROUP (ORDER BY {_NORMALIZED_RUNNING_STYLE}) FILTER (
            WHERE {_NORMALIZED_RUNNING_STYLE} <> 'unknown'
        ) AS common_running_style,
        COUNT(*)::int AS starts,
        AVG(h.last_three_furlongs_seconds) AS average_last_three_furlongs,
        AVG(h.corner_1_position) AS average_first_corner_position,
        AVG(h.corner_4_position) AS average_fourth_corner_position,
        AVG(
            CASE
                WHEN COALESCE(
                    h.corner_1_position,
                    h.corner_2_position,
                    h.corner_3_position,
                    h.corner_4_position
                ) IS NOT NULL
                 AND COALESCE(
                    h.corner_4_position,
                    h.corner_3_position,
                    h.corner_2_position,
                    h.corner_1_position
                ) IS NOT NULL
                    THEN COALESCE(
                        h.corner_1_position,
                        h.corner_2_position,
                        h.corner_3_position,
                        h.corner_4_position
                    ) - COALESCE(
                        h.corner_4_position,
                        h.corner_3_position,
                        h.corner_2_position,
                        h.corner_1_position
                    )
            END
        ) AS average_positions_gained,
        STDDEV_POP(
            CASE
                WHEN COALESCE(
                    h.corner_1_position,
                    h.corner_2_position,
                    h.corner_3_position,
                    h.corner_4_position
                ) IS NOT NULL
                 AND COALESCE(
                    h.corner_4_position,
                    h.corner_3_position,
                    h.corner_2_position,
                    h.corner_1_position
                ) IS NOT NULL
                    THEN COALESCE(
                        h.corner_1_position,
                        h.corner_2_position,
                        h.corner_3_position,
                        h.corner_4_position
                    ) - COALESCE(
                        h.corner_4_position,
                        h.corner_3_position,
                        h.corner_2_position,
                        h.corner_1_position
                    )
            END
        ) AS position_deviation,
        AVG(
            CASE
                WHEN left(COALESCE(h.track_code, ''), 1) IN ('1', '2')
                 AND h.is_finisher IS TRUE
                 AND h.distance_meters > 600
                 AND h.last_three_furlongs_seconds > 0
                 AND h.elapsed_seconds > h.last_three_furlongs_seconds
                THEN (((h.elapsed_seconds - h.last_three_furlongs_seconds) * 600.0 / (h.distance_meters - 600))
                      / h.last_three_furlongs_seconds) * 100.0 - 50.0
            END
        ) AS average_pci,
        COUNT(*) FILTER (WHERE hr.race_rpci < 48.0)::int AS sustained_pace_starts,
        COUNT(*) FILTER (WHERE hr.race_rpci < 48.0 AND h.finish_position <= 3)::int AS sustained_pace_top3,
        COUNT(*) FILTER (WHERE hr.race_rpci > 52.0)::int AS closing_sprint_starts,
        COUNT(*) FILTER (WHERE hr.race_rpci > 52.0 AND h.finish_position <= 3)::int AS closing_sprint_top3,
        MAX(h.distance_meters) FILTER (WHERE h.history_rank = 1)::int AS prior_distance_meters
    FROM recent_horse_runs AS h
    LEFT JOIN history_races AS hr ON hr.race_id = h.race_id
    WHERE h.horse_id = t.horse_id
) AS history ON TRUE
LEFT JOIN jockey_stats
  ON jockey_stats.jockey_id = t.jockey_id
ORDER BY
    CASE WHEN COALESCE(profile.main_style, history.common_running_style, 'unknown') = 'unknown' THEN 1 ELSE 0 END,
    t.horse_number
LIMIT :limit
"""


def _canonical_style(value: object) -> str:
    text = str(value or "unknown")
    return text if text in _STYLE_LABELS else "unknown"


def _style_label(value: object) -> str:
    """共通英字ラベルを公開用の日本語脚質へ変換する。"""

    return _STYLE_LABELS.get(str(value or "unknown"), "不明")


def _float_or_none(value: object) -> float | None:
    """DBの数値を公開用floatへ変換する。"""

    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _int_or_none(value: object) -> int | None:
    """DBの数値を公開用intへ変換する。"""

    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    return None


def _stability(value: object) -> tuple[float | None, str | None]:
    """騎手の1C-4C相関係数と、その安定度ラベルを返す。"""

    deviation = _float_or_none(value)
    if deviation is None:
        return None, "不明"
    return round(deviation, 3), "高" if deviation > 0.5 else "低"


def _tactical_fit_tags(
    row: dict[str, object],
    main_style: str,
    *,
    front_count: int,
    field_size: int,
) -> list[str]:
    """対象馬の前走距離差・ラップ実績・先行競争から戦術適合タグを組み立てる。"""

    tags: list[str] = []
    delta = _int_or_none(row.get("distance_delta_meters"))
    if delta is not None:
        if delta <= -400:
            tags.append("shortening_400m_plus")
        elif delta >= 400:
            tags.append("extension_400m_plus")
    sus_starts = _int_or_none(row.get("sustained_pace_starts")) or 0
    sus_top3 = _int_or_none(row.get("sustained_pace_top3")) or 0
    if sus_starts >= 1 and sus_top3 / sus_starts >= 0.34:
        tags.append("sustained_lap_proven")
    spr_starts = _int_or_none(row.get("closing_sprint_starts")) or 0
    spr_top3 = _int_or_none(row.get("closing_sprint_top3")) or 0
    if spr_starts >= 1 and spr_top3 / spr_starts >= 0.34:
        tags.append("closing_sprint_proven")
    horse_number = _int_or_none(row.get("horse_number")) or 99
    if main_style in {"front_runner", "stalker"} and front_count >= 2 and horse_number <= max(3, field_size // 3):
        tags.append("inner_front_pressure_risk")
    if main_style in {"closer", "deep_closer"} and (_float_or_none(row.get("average_positions_gained")) or 0.0) >= 2.0:
        tags.append("strong_position_gainer")
    return tags


def _beneficiary(
    row: dict[str, object],
    main_style: str,
    *,
    front_count: int = 0,
    field_size: int = 0,
) -> PaceBeneficiaryItem:
    """SQL行を脚質候補へ変換する。"""

    return PaceBeneficiaryItem(
        horse_number=int(row["horse_number"]),
        horse_name=clean_whitespace(row.get("horse_name")) or "",
        main_style=main_style,
        main_style_label=_style_label(main_style),
        average_positions_gained=_float_or_none(row.get("average_positions_gained")),
        average_fourth_corner_position=_float_or_none(row.get("average_fourth_corner_position")),
        average_last_three_furlongs=_float_or_none(row.get("average_last_three_furlongs")),
        average_pci=_float_or_none(row.get("average_pci")),
        sustained_pace_starts=_int_or_none(row.get("sustained_pace_starts")) or 0,
        sustained_pace_top3=_int_or_none(row.get("sustained_pace_top3")) or 0,
        closing_sprint_starts=_int_or_none(row.get("closing_sprint_starts")) or 0,
        closing_sprint_top3=_int_or_none(row.get("closing_sprint_top3")) or 0,
        distance_delta_meters=_int_or_none(row.get("distance_delta_meters")),
        tactical_fit_tags=_tactical_fit_tags(row, main_style, front_count=front_count, field_size=field_size),
    )


def _regime_beneficiaries(
    known: list[tuple[dict[str, object], str]],
    *,
    front_count: int,
    field_size: int,
    course_rpci: float | None,
) -> tuple[list[PaceBeneficiaryItem], list[PaceBeneficiaryItem], list[PaceBeneficiaryItem]]:
    """前傾持続恩恵馬・後傾瞬発恩恵馬・先行負荷リスク馬を構築する。"""

    sustained_pool: list[tuple[float, PaceBeneficiaryItem]] = []
    sprint_pool: list[tuple[float, PaceBeneficiaryItem]] = []
    pressure_risks: list[PaceBeneficiaryItem] = []
    for row, style in known:
        item = _beneficiary(row, style, front_count=front_count, field_size=field_size)
        gained = item.average_positions_gained or 0.0
        shortening_bonus = 0.45 if "shortening_400m_plus" in item.tactical_fit_tags else 0.0
        if item.sustained_pace_top3 > 0 or shortening_bonus > 0 or gained >= 1.5:
            sus_score = (
                (item.sustained_pace_top3 + 0.5) / (item.sustained_pace_starts + 2)
                + shortening_bonus
                + max(0.0, gained) * 0.08
            )
            sustained_pool.append((sus_score, item))
        if item.closing_sprint_top3 > 0 or style in {"front_runner", "stalker"}:
            fourth_pos = (
                item.average_fourth_corner_position if item.average_fourth_corner_position is not None else 12.0
            )
            forward_bonus = max(0.0, (6.0 - fourth_pos) * 0.08) if style in {"front_runner", "stalker"} else 0.0
            spr_score = (item.closing_sprint_top3 + 0.5) / (item.closing_sprint_starts + 2) + forward_bonus
            sprint_pool.append((spr_score, item))
        if "inner_front_pressure_risk" in item.tactical_fit_tags or (
            style == "front_runner" and (front_count >= 3 or (course_rpci is not None and course_rpci < 47.5))
        ):
            pressure_risks.append(item)
    sustained_pool.sort(key=lambda pair: (-pair[0], pair[1].horse_number))
    sprint_pool.sort(key=lambda pair: (-pair[0], pair[1].horse_number))
    return (
        [item for _, item in sustained_pool[:5]],
        [item for _, item in sprint_pool[:5]],
        pressure_risks[:5],
    )


def _specialist(row: dict[str, object]) -> JockeyPositionSpecialist:
    """SQL行を位置取りスペシャリストへ変換する。"""

    stability, label = _stability(row.get("jockey_position_stability"))
    return JockeyPositionSpecialist(
        horse_number=int(row["horse_number"]),
        horse_name=clean_whitespace(row.get("horse_name")) or "",
        jockey_code=str(row["jockey_id"]) if row.get("jockey_id") is not None else None,
        jockey_name=clean_person_name(row.get("jockey_name")),
        position_stability=stability,
        position_stability_label=label,
        average_positions_gained=_float_or_none(row.get("jockey_average_positions_gained")),
    )


def build_race_pace_identify_beneficiaries_tool(database: JvDataDatabase) -> Callable[..., object]:
    """共有read-only DBを注入したrace_pace_identify_beneficiaries関数を作る。"""

    async def race_pace_identify_beneficiaries(
        race_code: RaceCode,
    ) -> RacePaceIdentifyBeneficiariesOutput:
        """脚質・位置変化・騎手の位置安定度から展開候補を分類する。"""

        obs = observation_parameters(race_code)
        rows = await fetch_rows(
            database,
            _SQL,
            {"race_code": race_code, "analysis_local": obs["analysis_local"], "limit": 100},
            disable_jit=True,
        )
        known: list[tuple[dict[str, object], str]] = []
        uncertain: list[UncertainStyleHorse] = []
        for row in rows:
            style = _canonical_style(row.get("main_style") or row.get("common_running_style"))
            if style == "unknown":
                uncertain.append(
                    UncertainStyleHorse(
                        horse_number=int(row["horse_number"]),
                        horse_name=clean_whitespace(row.get("horse_name")) or "",
                        main_style="unknown",
                        main_style_label="不明",
                    )
                )
            else:
                known.append((row, style))

        closers = sorted(
            [row for row, style in known if style in {"closer", "deep_closer"}],
            key=lambda row: _float_or_none(row.get("average_positions_gained")) or -99.0,
            reverse=True,
        )[:5]
        front_runners = sorted(
            [row for row, style in known if style in {"front_runner", "stalker"}],
            key=lambda row: (
                _float_or_none(row.get("average_fourth_corner_position"))
                if row.get("average_fourth_corner_position") is not None
                else 99.0
            ),
        )[:5]
        front_count = sum(1 for _, style in known if style in {"front_runner", "stalker"})
        field_size = len(rows)
        course_rpci = _float_or_none(rows[0].get("course_baseline_rpci")) if rows else None
        sustained_list, sprint_list, risk_list = _regime_beneficiaries(
            known, front_count=front_count, field_size=field_size, course_rpci=course_rpci
        )
        specialist_candidates = [
            (row, stability)
            for row in rows
            if (stability := _stability(row.get("jockey_position_stability"))[0]) is not None
        ]
        specialists = [
            row for row, _ in sorted(specialist_candidates, key=lambda candidate: candidate[1], reverse=True)[:5]
        ]
        return RacePaceIdentifyBeneficiariesOutput(
            race_code=race_code,
            race_name=clean_whitespace(rows[0].get("race_name")) if rows else None,
            closers=[
                _beneficiary(
                    row,
                    _canonical_style(row.get("main_style") or row.get("common_running_style")),
                    front_count=front_count,
                    field_size=field_size,
                )
                for row in closers
            ],
            front_runners=[
                _beneficiary(
                    row,
                    _canonical_style(row.get("main_style") or row.get("common_running_style")),
                    front_count=front_count,
                    field_size=field_size,
                )
                for row in front_runners
            ],
            positional_specialists=[_specialist(row) for row in specialists],
            uncertain_style_horses=uncertain,
            count=len(closers) + len(front_runners),
            course_baseline_rpci=course_rpci,
            course_lap_regime=classify_lap_regime(course_rpci),
            sustained_pace_beneficiaries=sustained_list,
            closing_sprint_beneficiaries=sprint_list,
            front_pressure_risks=risk_list,
        )

    return race_pace_identify_beneficiaries
