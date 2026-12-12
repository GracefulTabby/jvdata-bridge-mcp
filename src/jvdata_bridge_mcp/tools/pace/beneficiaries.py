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


_NORMALIZED_RUNNING_STYLE = normalized_running_style_sql("h.running_style_code")


_SQL = f"""
WITH race_context AS MATERIALIZED (
    SELECT race_date, race_name, scheduled_start_at
    FROM jv_data.races
    WHERE race_id = :race_code
), target AS MATERIALIZED (
    SELECT DISTINCT ON (c.race_id, c.horse_number)
        c.race_id,
        c.horse_number,
        c.horse_id,
        c.horse_name,
        COALESCE(jc.jockey_after_id, c.jockey_id) AS jockey_id,
        CASE WHEN jc.jockey_after_id IS NOT NULL THEN jc.jockey_after_name ELSE c.jockey_name END AS jockey_name,
        r.race_date,
        r.race_name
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
    SELECT h.*
    FROM jv_mart.horse_runs AS h
    WHERE h.horse_id = ANY(ARRAY(SELECT horse_id FROM target))
      AND {before_target_race_sql("h", "(SELECT race_date FROM race_context)")}
      AND (h.is_final_result IS TRUE OR h.result_status_code='provisional_complete')
      AND h.is_complete_result IS TRUE AND h.is_starter IS TRUE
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
        ) AS position_deviation
    FROM (
        SELECT
            h.*,
            ROW_NUMBER() OVER (ORDER BY h.race_date DESC, h.race_id DESC) AS history_rank
        FROM eligible_horse_runs AS h
        WHERE h.horse_id = t.horse_id
    ) AS h
    WHERE h.history_rank <= 15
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

    return float(value) if isinstance(value, int | float) else None


def _stability(value: object) -> tuple[float | None, str | None]:
    """騎手の1C-4C相関係数と、その安定度ラベルを返す。"""

    deviation = _float_or_none(value)
    if deviation is None:
        return None, "不明"
    return round(deviation, 3), "高" if deviation > 0.5 else "低"


def _beneficiary(row: dict[str, object], main_style: str) -> PaceBeneficiaryItem:
    """SQL行を脚質候補へ変換する。"""

    return PaceBeneficiaryItem(
        horse_number=int(row["horse_number"]),
        horse_name=clean_whitespace(row.get("horse_name")) or "",
        main_style=main_style,
        main_style_label=_style_label(main_style),
        average_positions_gained=_float_or_none(row.get("average_positions_gained")),
        average_fourth_corner_position=_float_or_none(row.get("average_fourth_corner_position")),
        average_last_three_furlongs=_float_or_none(row.get("average_last_three_furlongs")),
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
                _beneficiary(row, _canonical_style(row.get("main_style") or row.get("common_running_style")))
                for row in closers
            ],
            front_runners=[
                _beneficiary(row, _canonical_style(row.get("main_style") or row.get("common_running_style")))
                for row in front_runners
            ],
            positional_specialists=[_specialist(row) for row in specialists],
            uncertain_style_horses=uncertain,
            count=len(closers) + len(front_runners),
        )

    return race_pace_identify_beneficiaries
