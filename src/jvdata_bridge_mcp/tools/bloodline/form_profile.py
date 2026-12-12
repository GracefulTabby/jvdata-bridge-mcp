"""対象馬の3代血統・近走フォーム・距離/馬場別家族適性を統合取得するMCPツール。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Callable

from pydantic import BaseModel, ConfigDict, Field

from jvdata_bridge_mcp.database import JvDataDatabase
from jvdata_bridge_mcp.tools._race_boundary import before_target_race_sql
from jvdata_bridge_mcp.tools._runtime import fetch_rows
from jvdata_bridge_mcp.tools._text import (
    FlexibleHorseNumber,
    clean_whitespace,
    normalize_horse_number,
    surface_from_track,
)
from jvdata_bridge_mcp.tools.bloodline._pedigree_data import (
    ancestor_by_relation,
    clean_breeding_id,
    detect_inbreeding_3gen,
    unpack_pedigree,
)
from jvdata_bridge_mcp.tools.pace._normalization import normalize_running_style

RaceCode = Annotated[str, Field(description="対象レースを識別する16桁のレースコード")]
RecentRuns = Annotated[int, Field(ge=1, le=20, description="返却する近走数。1〜20、既定5")]


class HorseRecentFormRun(BaseModel):
    """対象馬の重複なし近走1件。"""

    model_config = ConfigDict(extra="forbid")

    recent_race_code: str = Field(description="近走レースコード")
    race_date: str | None = Field(default=None, description="開催日")
    racecourse_name: str | None = Field(default=None, description="競馬場名")
    race_name: str | None = Field(default=None, description="レース名")
    distance_meters: int | None = Field(default=None, description="距離。m")
    track_name: str | None = Field(default=None, description="走路名")
    surface: str | None = Field(default=None, description="走路材質")
    track_condition: str | None = Field(default=None, description="馬場状態")
    finish_position: int | None = Field(default=None, description="着順")
    time_difference_seconds: float | None = Field(default=None, description="勝馬とのタイム差。秒")
    last_three_furlongs_seconds: float | None = Field(default=None, description="上がり3ハロン。秒")
    running_style: str = Field(default="unknown", description="正規化脚質")
    is_final_result: bool | None = None
    result_status_code: str | None = None


class AptitudeBucket(BaseModel):
    """走路・距離帯・馬場別の成績サマリー1件。"""

    model_config = ConfigDict(extra="forbid")

    surface: str = Field(description="走路材質")
    distance_band: str = Field(description="距離帯（<=1400 / 1401-1800 / 1801-2200 / >=2201）")
    ground_group: str = Field(description="馬場群（dry=良 / wet=稍重・重・不良 / all）")
    starts: int = Field(description="出走数")
    wins: int = Field(description="勝利数")
    top3_finishes: int = Field(description="3着以内数")
    win_rate: float | None = Field(default=None, description="勝率（0〜1）")
    top3_rate: float | None = Field(default=None, description="複勝率（0〜1）")


class BloodlineFormProfileOutput(BaseModel):
    """対象馬の血統構成、重複なし近走フォーム、距離・馬場適性。"""

    race_code: str = Field(default="", description="レースコード")
    horse_number: int | None = Field(default=None, description="馬番")
    horse_id: str | None = Field(default=None, description="競走馬ID")
    horse_name: str | None = Field(default=None, description="馬名")
    target_surface: str | None = Field(default=None, description="対象レースの走路材質")
    sire_name: str | None = Field(default=None, description="父馬名")
    dam_name: str | None = Field(default=None, description="母馬名")
    dam_sire_name: str | None = Field(default=None, description="母父名（BMS）")
    inbreeding_3gen: list[str] = Field(default_factory=list, description="3代以内インブリード")
    recent_runs: list[HorseRecentFormRun] = Field(default_factory=list, description="重複なし近走フォーム")
    horse_aptitude_summary: list[AptitudeBucket] = Field(
        default_factory=list, description="対象馬自身の走路・距離帯・馬場別成績"
    )
    sire_progeny_aptitude: list[AptitudeBucket] = Field(
        default_factory=list, description="父産駒の対象走路における距離帯・馬場別成績（対象馬除外）"
    )
    bms_progeny_aptitude: list[AptitudeBucket] = Field(
        default_factory=list, description="母父産駒の対象走路における距離帯・馬場別成績（対象馬除外）"
    )


_SQL = f"""
WITH target AS (
    SELECT
        c.horse_id,
        c.horse_number,
        c.horse_name,
        r.race_date,
        r.track_code,
        r.track_name,
        dh.pedigree_three_generations
    FROM jv_mart.race_cards AS c
    JOIN jv_data.races AS r ON r.race_id = c.race_id
    LEFT JOIN jv_data.horses AS dh ON dh.horse_id = c.horse_id
    WHERE c.race_id = :race_code AND c.horse_number = :horse_number
    LIMIT 1
)
SELECT
    t.horse_number,
    t.horse_id,
    t.horse_name,
    t.race_date AS target_race_date,
    t.track_code AS target_track_code,
    t.track_name AS target_track_name,
    t.pedigree_three_generations,
    h.race_id AS recent_race_code,
    h.race_date,
    h.venue_name AS racecourse_name,
    h.race_name,
    h.finish_position,
    h.time_difference_seconds,
    h.is_final_result,
    h.result_status_code,
    h.distance_meters,
    h.track_code,
    h.track_name,
    h.track_condition,
    h.last_three_furlongs_seconds,
    h.running_style_code
FROM target AS t
LEFT JOIN LATERAL (
    SELECT
        hr.*,
        CASE WHEN hr.track_name LIKE '%芝%' THEN pr.turf_condition_name ELSE pr.dirt_condition_name END
            AS track_condition
    FROM jv_mart.horse_runs AS hr
    LEFT JOIN jv_data.races AS pr ON pr.race_id = hr.race_id
    WHERE hr.horse_id = t.horse_id
      AND {before_target_race_sql("hr", "t.race_date")}
      AND (hr.is_final_result IS TRUE OR hr.result_status_code = 'provisional_complete')
      AND hr.is_complete_result IS TRUE
      AND hr.is_starter IS TRUE
    ORDER BY hr.race_date DESC, hr.race_id DESC
    LIMIT :recent_runs
) AS h ON TRUE
ORDER BY h.race_date DESC NULLS LAST, h.race_id DESC NULLS LAST
LIMIT :limit
"""

_HORSE_APTITUDE_SQL = f"""
SELECT
    CASE
        WHEN hr.track_name LIKE '%障害%' THEN 'jump'
        WHEN hr.track_name LIKE '%芝%' THEN 'turf'
        ELSE 'dirt'
    END AS surface,
    CASE
        WHEN hr.distance_meters <= 1400 THEN '<=1400'
        WHEN hr.distance_meters <= 1800 THEN '1401-1800'
        WHEN hr.distance_meters <= 2200 THEN '1801-2200'
        ELSE '>=2201'
    END AS distance_band,
    CASE
        WHEN CASE WHEN hr.track_name LIKE '%芝%' THEN pr.turf_condition_name ELSE pr.dirt_condition_name END
            IN ('稍重', '重', '不良') THEN 'wet'
        ELSE 'dry'
    END AS ground_group,
    COUNT(*) AS starts,
    COUNT(*) FILTER (WHERE hr.finish_position = 1) AS wins,
    COUNT(*) FILTER (WHERE hr.finish_position BETWEEN 1 AND 3) AS top3_finishes
FROM jv_mart.horse_runs AS hr
LEFT JOIN jv_data.races AS pr ON pr.race_id = hr.race_id
WHERE hr.horse_id = :horse_id
  AND {before_target_race_sql("hr", "CAST(:target_date AS date)")}
  AND (hr.is_final_result IS TRUE OR hr.result_status_code = 'provisional_complete')
  AND hr.is_complete_result IS TRUE
  AND hr.is_starter IS TRUE
  AND hr.venue_code BETWEEN '01' AND '10'
  AND hr.distance_meters IS NOT NULL
GROUP BY 1, 2, 3
ORDER BY starts DESC, surface, distance_band, ground_group
"""

_FAMILY_APTITUDE_SQL = f"""
WITH family AS MATERIALIZED (
    SELECT
        horse_id,
        pedigree_three_generations -> 0 ->> 'f018_a' AS sire_id,
        pedigree_three_generations -> 4 ->> 'f018_a' AS bms_id
    FROM jv_data.horses
    WHERE horse_id <> :horse_id
      AND (
          pedigree_three_generations -> 0 ->> 'f018_a' = :sire_id
          OR pedigree_three_generations -> 4 ->> 'f018_a' = :bms_id
      )
), wet_races AS MATERIALIZED (
    SELECT wr.race_id
    FROM jv_data.races AS wr
    WHERE {before_target_race_sql("wr", "CAST(:target_date AS date)")}
      AND wr.venue_code BETWEEN '01' AND '10'
      AND CASE WHEN :surface = 'turf' THEN wr.turf_condition_name ELSE wr.dirt_condition_name END
          IN ('稍重', '重', '不良')
), scoped_runs AS MATERIALIZED (
    SELECT
        CASE WHEN f.sire_id = :sire_id THEN 'sire' END AS is_sire,
        CASE WHEN f.bms_id = :bms_id THEN 'bms' END AS is_bms,
        hr.distance_meters,
        hr.finish_position,
        CASE WHEN wr.race_id IS NOT NULL THEN 'wet' ELSE 'dry' END AS ground_group
    FROM family AS f
    JOIN jv_mart.horse_runs AS hr ON hr.horse_id = f.horse_id
    LEFT JOIN wet_races AS wr ON wr.race_id = hr.race_id
    WHERE {before_target_race_sql("hr", "CAST(:target_date AS date)")}
      AND (hr.is_final_result IS TRUE OR hr.result_status_code = 'provisional_complete')
      AND hr.is_complete_result IS TRUE
      AND hr.is_starter IS TRUE
      AND hr.venue_code BETWEEN '01' AND '10'
      AND hr.distance_meters IS NOT NULL
      AND CASE
              WHEN hr.track_name LIKE '%障害%' THEN 'jump'
              WHEN hr.track_name LIKE '%芝%' THEN 'turf'
              ELSE 'dirt'
          END = :surface
), split_roles AS (
    SELECT 'sire' AS role, distance_meters, finish_position, ground_group FROM scoped_runs WHERE is_sire = 'sire'
    UNION ALL
    SELECT 'bms' AS role, distance_meters, finish_position, ground_group FROM scoped_runs WHERE is_bms = 'bms'
)
SELECT
    role,
    :surface AS surface,
    CASE
        WHEN distance_meters <= 1400 THEN '<=1400'
        WHEN distance_meters <= 1800 THEN '1401-1800'
        WHEN distance_meters <= 2200 THEN '1801-2200'
        ELSE '>=2201'
    END AS distance_band,
    ground_group,
    COUNT(*) AS starts,
    COUNT(*) FILTER (WHERE finish_position = 1) AS wins,
    COUNT(*) FILTER (WHERE finish_position BETWEEN 1 AND 3) AS top3_finishes
FROM split_roles
GROUP BY role, distance_band, ground_group
ORDER BY role, distance_band, ground_group
"""


def _bucket(row: Mapping[str, object]) -> AptitudeBucket:
    starts = int(row.get("starts") or 0)
    wins = int(row.get("wins") or 0)
    top3 = int(row.get("top3_finishes") or 0)
    return AptitudeBucket(
        surface=str(row.get("surface") or "unknown"),
        distance_band=str(row.get("distance_band") or "unknown"),
        ground_group=str(row.get("ground_group") or "all"),
        starts=starts,
        wins=wins,
        top3_finishes=top3,
        win_rate=round(wins / starts, 4) if starts else None,
        top3_rate=round(top3 / starts, 4) if starts else None,
    )


def build_bloodline_form_profile_tool(database: JvDataDatabase) -> Callable[..., object]:
    """共有read-only DBを注入したbloodline_form_profile関数を作る。"""

    async def bloodline_form_profile(
        horse_number: FlexibleHorseNumber,
        race_code: RaceCode,
        recent_runs: RecentRuns = 5,
    ) -> BloodlineFormProfileOutput:
        """対象馬の3代血統・重複なし近走フォーム・距離馬場別適性を統合取得する。

        第3代までの主要血統とインブリード構成、対象馬の直近出走明細、および対象馬自身・
        父産駒・母父産駒の距離帯×馬場別成績を返す。

        Args:
            horse_number: 対象レースの馬番（1〜18、整数または文字列）。
            race_code: 対象レースのレースコード。
            recent_runs: 取得する近走数（1〜20、既定5）。

        Returns:
            血統と近走適性プロフィール。
        """

        normalized_horse_number = normalize_horse_number(horse_number)
        bounded_runs = max(1, min(recent_runs, 20))
        rows = await fetch_rows(
            database,
            _SQL,
            {
                "horse_number": normalized_horse_number,
                "race_code": race_code,
                "recent_runs": bounded_runs,
                "limit": 500,
            },
            disable_jit=True,
        )
        if not rows:
            return BloodlineFormProfileOutput(
                race_code=race_code,
                horse_number=normalized_horse_number,
                recent_runs=[],
            )
        head = rows[0]
        horse_id = str(head.get("horse_id") or "")
        horse_name = clean_whitespace(head.get("horse_name"))
        num = int(head["horse_number"]) if head.get("horse_number") is not None else normalized_horse_number
        target_surface = surface_from_track(head.get("target_track_code"), head.get("target_track_name"))
        unpacked = unpack_pedigree(head.get("pedigree_three_generations"))
        sire = ancestor_by_relation(unpacked, "sire")
        dam = ancestor_by_relation(unpacked, "dam")
        bms = ancestor_by_relation(unpacked, "dam_sire")
        sire_id = clean_breeding_id(sire.get("ancestor_breeding_id")) if sire else None
        bms_id = clean_breeding_id(bms.get("ancestor_breeding_id")) if bms else None

        runs = [
            HorseRecentFormRun(
                recent_race_code=str(row["recent_race_code"]),
                race_date=str(row["race_date"]) if row.get("race_date") is not None else None,
                racecourse_name=clean_whitespace(row.get("racecourse_name")),
                race_name=clean_whitespace(row.get("race_name")),
                distance_meters=int(row["distance_meters"]) if row.get("distance_meters") is not None else None,
                track_name=clean_whitespace(row.get("track_name")),
                surface=surface_from_track(row.get("track_code"), row.get("track_name")),
                track_condition=clean_whitespace(row.get("track_condition")),
                finish_position=int(row["finish_position"]) if row.get("finish_position") is not None else None,
                time_difference_seconds=(
                    float(row["time_difference_seconds"]) if row.get("time_difference_seconds") is not None else None
                ),
                last_three_furlongs_seconds=(
                    float(row["last_three_furlongs_seconds"])
                    if row.get("last_three_furlongs_seconds") is not None
                    else None
                ),
                running_style=normalize_running_style(
                    str(row["running_style_code"]) if row.get("running_style_code") is not None else None
                ),
                is_final_result=row.get("is_final_result") if isinstance(row.get("is_final_result"), bool) else None,
                result_status_code=str(row["result_status_code"]) if row.get("result_status_code") else None,
            )
            for row in rows
            if row.get("recent_race_code")
        ]

        target_date = head.get("target_race_date")
        horse_aptitude: list[AptitudeBucket] = []
        sire_aptitude: list[AptitudeBucket] = []
        bms_aptitude: list[AptitudeBucket] = []
        if horse_id and target_date:
            horse_rows = await fetch_rows(
                database,
                _HORSE_APTITUDE_SQL,
                {"race_code": race_code, "horse_id": horse_id, "target_date": target_date},
                disable_jit=True,
            )
            horse_aptitude = [_bucket(row) for row in horse_rows]
            if (sire_id or bms_id) and target_surface in {"turf", "dirt", "jump"}:
                family_rows = await fetch_rows(
                    database,
                    _FAMILY_APTITUDE_SQL,
                    {
                        "race_code": race_code,
                        "horse_id": horse_id,
                        "sire_id": sire_id or "__none__",
                        "bms_id": bms_id or "__none__",
                        "target_date": target_date,
                        "surface": target_surface,
                    },
                    disable_jit=True,
                )
                for row in family_rows:
                    if row.get("role") == "sire":
                        sire_aptitude.append(_bucket(row))
                    elif row.get("role") == "bms":
                        bms_aptitude.append(_bucket(row))

        return BloodlineFormProfileOutput(
            race_code=race_code,
            horse_number=num,
            horse_id=horse_id or None,
            horse_name=horse_name,
            target_surface=target_surface if target_surface != "unknown" else None,
            sire_name=str(sire["ancestor_name"]) if sire and sire.get("ancestor_name") else None,
            dam_name=str(dam["ancestor_name"]) if dam and dam.get("ancestor_name") else None,
            dam_sire_name=str(bms["ancestor_name"]) if bms and bms.get("ancestor_name") else None,
            inbreeding_3gen=detect_inbreeding_3gen(unpacked),
            recent_runs=runs,
            horse_aptitude_summary=horse_aptitude,
            sire_progeny_aptitude=sire_aptitude,
            bms_progeny_aptitude=bms_aptitude,
        )

    return bloodline_form_profile
