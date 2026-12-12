"""出走馬の父系・母父系コース適性と道悪適性を集計する血統スコアボードMCPツール。"""

from __future__ import annotations

import json
from typing import Annotated, Callable

from pydantic import BaseModel, ConfigDict, Field

from jvdata_bridge_mcp.database import JvDataDatabase
from jvdata_bridge_mcp.tools._race_boundary import before_target_race_sql
from jvdata_bridge_mcp.tools._runtime import fetch_rows
from jvdata_bridge_mcp.tools._text import clean_whitespace, surface_from_track
from jvdata_bridge_mcp.tools.bloodline._pedigree_data import (
    ancestor_by_relation,
    clean_breeding_id,
    detect_inbreeding_3gen,
    unpack_pedigree,
)

RaceCode = Annotated[str, Field(description="対象レースを識別する16桁のレースコード")]
Limit = Annotated[int, Field(description="返却する最大件数")]


class BloodlineScoreboardItem(BaseModel):
    """対象レースの出走馬別血統適性スコアボード1件。"""

    model_config = ConfigDict(extra="forbid")

    race_code: str = Field(description="レースコード")
    horse_number: int = Field(description="馬番")
    horse_id: str = Field(description="競走馬ID")
    horse_name: str | None = Field(default=None, description="馬名")
    sire_name: str | None = Field(default=None, description="父馬名")
    sire_breeding_id: str | None = Field(default=None, description="父の繁殖登録番号")
    dam_name: str | None = Field(default=None, description="母馬名")
    dam_sire_name: str | None = Field(default=None, description="母父名（BMS）")
    dam_sire_breeding_id: str | None = Field(default=None, description="母父の繁殖登録番号")
    inbreeding_3gen: list[str] = Field(default_factory=list, description="3代以内インブリード")
    sire_course_starts: int = Field(default=0, description="父産駒の同走路±200m出走数（対象馬除外）")
    sire_course_wins: int = Field(default=0, description="父産駒の同走路±200m勝利数")
    sire_course_top3: int = Field(default=0, description="父産駒の同走路±200m 3着以内数")
    sire_sample_horses: int = Field(default=0, description="父産駒の集計対象頭数")
    sire_raw_win_rate: float | None = Field(default=None, description="父産駒の勝率（0〜1）")
    sire_shrunk_win_rate: float | None = Field(default=None, description="父産駒の縮小推定勝率（0〜1）")
    sire_raw_top3_rate: float | None = Field(default=None, description="父産駒の複勝率（0〜1）")
    sire_shrunk_top3_rate: float | None = Field(default=None, description="父産駒の縮小推定複勝率（0〜1）")
    bms_course_starts: int = Field(default=0, description="母父産駒の同走路±200m出走数（対象馬除外）")
    bms_course_wins: int = Field(default=0, description="母父産駒の同走路±200m勝利数")
    bms_course_top3: int = Field(default=0, description="母父産駒の同走路±200m 3着以内数")
    bms_sample_horses: int = Field(default=0, description="母父産駒の集計対象頭数")
    bms_raw_top3_rate: float | None = Field(default=None, description="母父産駒の複勝率（0〜1）")
    bms_shrunk_top3_rate: float | None = Field(default=None, description="母父産駒の縮小推定複勝率（0〜1）")
    sire_wet_starts: int = Field(default=0, description="父産駒の同走路・道悪（稍重〜不良）出走数")
    sire_wet_top3: int = Field(default=0, description="父産駒の同走路・道悪3着以内数")
    sire_wet_top3_rate: float | None = Field(default=None, description="父産駒の同走路・道悪複勝率（0〜1）")
    pedigree_aptitude_score: float | None = Field(
        default=None,
        description="父65%+母父35%の縮小推定複勝率に基づく血統適性指標（記述統計）",
    )


class BloodlineScoreboardOutput(BaseModel):
    """対象レースの出走馬別血統適性スコアボード。"""

    race_code: str = Field(default="", description="レースコード")
    surface: str | None = Field(default=None, description="対象走路材質")
    distance_range: list[int] = Field(default_factory=list, description="集計対象の距離範囲（±200m）")
    reference_win_rate: float | None = Field(default=None, description="同条件JRA基準勝率")
    reference_top3_rate: float | None = Field(default=None, description="同条件JRA基準複勝率")
    result_policy: str = "complete_official_or_provisional; provisional_can_be_revised"
    score_semantics: str = (
        "descriptive_sire_and_bms_course_aptitude; target_horse_excluded; shrunk_with_20_prior_starts; "
        "0.65*sire_shrunk_top3_rate+0.35*bms_shrunk_top3_rate"
    )
    scoreboard: list[BloodlineScoreboardItem] = Field(description="出走馬別の血統適性一覧")


_TARGET_SQL = """
SELECT DISTINCT ON (c.horse_number)
    c.race_id AS race_code,
    c.horse_number,
    c.horse_id,
    c.horse_name,
    r.race_date,
    r.distance_meters,
    r.track_code,
    r.track_name,
    h.pedigree_three_generations
FROM jv_mart.race_cards AS c
JOIN jv_data.races AS r ON r.race_id = c.race_id
LEFT JOIN jv_data.horses AS h ON h.horse_id = c.horse_id
WHERE c.race_id = :race_code
  AND c.horse_number IS NOT NULL
ORDER BY c.horse_number, c.horse_id
"""

_RELATIVE_SQL = """
SELECT
    horse_id,
    pedigree_three_generations -> 0 ->> 'f018_a' AS sire_id,
    pedigree_three_generations -> 4 ->> 'f018_a' AS bms_id
FROM jv_data.horses
WHERE pedigree_three_generations -> 0 ->> 'f018_a' = ANY(:sire_ids)
   OR pedigree_three_generations -> 4 ->> 'f018_a' = ANY(:bms_ids)
"""

_STATS_SQL = f"""
WITH links AS MATERIALIZED (
    SELECT *
    FROM jsonb_to_recordset(CAST(:links AS jsonb)) AS x(family_key text, horse_id text)
), wet_races AS MATERIALIZED (
    SELECT wr.race_id
    FROM jv_data.races AS wr
    WHERE {before_target_race_sql("wr", "CAST(:target_date AS date)")}
      AND wr.venue_code BETWEEN '01' AND '10'
      AND CASE WHEN :surface = 'turf' THEN wr.turf_condition_name ELSE wr.dirt_condition_name END
          IN ('稍重', '重', '不良')
), per_horse AS MATERIALIZED (
    SELECT
        h.horse_id,
        COUNT(*) FILTER (WHERE h.distance_meters BETWEEN :distance_min AND :distance_max) AS course_starts,
        COUNT(*) FILTER (WHERE h.distance_meters BETWEEN :distance_min AND :distance_max AND h.finish_position = 1)
            AS course_wins,
        COUNT(*) FILTER (
            WHERE h.distance_meters BETWEEN :distance_min AND :distance_max AND h.finish_position BETWEEN 1 AND 3
        ) AS course_top3,
        COUNT(*) FILTER (WHERE wr.race_id IS NOT NULL) AS wet_starts,
        COUNT(*) FILTER (WHERE wr.race_id IS NOT NULL AND h.finish_position BETWEEN 1 AND 3) AS wet_top3
    FROM jv_mart.horse_runs AS h
    LEFT JOIN wet_races AS wr ON wr.race_id = h.race_id
    WHERE h.horse_id = ANY(:relative_horse_ids)
      AND {before_target_race_sql("h", "CAST(:target_date AS date)")}
      AND (h.is_final_result IS TRUE OR h.result_status_code = 'provisional_complete')
      AND h.is_complete_result IS TRUE
      AND h.is_starter IS TRUE
      AND h.venue_code BETWEEN '01' AND '10'
      AND CASE
              WHEN h.track_name LIKE '%障害%' THEN 'jump'
              WHEN h.track_name LIKE '%芝%' THEN 'turf'
              ELSE 'dirt'
          END = :surface
      AND (h.distance_meters BETWEEN :distance_min AND :distance_max OR wr.race_id IS NOT NULL)
    GROUP BY h.horse_id
)
SELECT
    l.family_key,
    COALESCE(SUM(ph.course_starts), 0)::bigint AS course_starts,
    COUNT(*) FILTER (WHERE ph.course_starts > 0)::bigint AS course_sample_horses,
    COALESCE(SUM(ph.course_wins), 0)::bigint AS course_wins,
    COALESCE(SUM(ph.course_top3), 0)::bigint AS course_top3,
    COALESCE(SUM(ph.wet_starts), 0)::bigint AS wet_starts,
    COALESCE(SUM(ph.wet_top3), 0)::bigint AS wet_top3
FROM links AS l
JOIN per_horse AS ph ON ph.horse_id = l.horse_id
GROUP BY l.family_key
"""

_BASELINE_SQL = f"""
SELECT
    COUNT(*)::float / NULLIF(SUM(starters), 0) AS win_rate,
    SUM(LEAST(3, starters))::float / NULLIF(SUM(starters), 0) AS top3_rate
FROM jv_data.races AS baseline_race
WHERE {before_target_race_sql("baseline_race", "CAST(:target_date AS date)")}
  AND is_complete_result IS TRUE
  AND starters > 0
  AND venue_code BETWEEN '01' AND '10'
  AND distance_meters BETWEEN :distance_min AND :distance_max
  AND CASE
          WHEN track_name LIKE '%障害%' THEN 'jump'
          WHEN track_name LIKE '%芝%' THEN 'turf'
          ELSE 'dirt'
      END = :surface
"""

_PRIOR_STARTS = 20


def _shrink_rate(successes: int, starts: int, reference: float | None) -> tuple[float | None, float | None]:
    if starts <= 0:
        return None, None
    raw = round(successes / starts, 4)
    if reference is None:
        return raw, None
    shrunk = round((successes + _PRIOR_STARTS * float(reference)) / (starts + _PRIOR_STARTS), 4)
    return raw, shrunk


def build_bloodline_scoreboard_tool(database: JvDataDatabase) -> Callable[..., object]:
    """共有read-only DBを注入したbloodline_scoreboard関数を作る。"""

    async def bloodline_scoreboard(race_code: RaceCode, limit: Limit = 100) -> BloodlineScoreboardOutput:
        """対象レース出走馬の父系・母父系コース適性と道悪適性を一覧する。

        各出走馬の父母・母父・3代インブリードと、対象馬自身を除いた父産駒・母父産駒の
        同走路・同距離帯（±200m）実績および道悪実績を縮小推定付きで返す。

        Args:
            race_code: 対象レースのレースコード。
            limit: 返却する最大件数。

        Returns:
            出走馬別の血統適性スコアボード。
        """

        capped_limit = max(1, min(limit, 1_000))
        cards = await fetch_rows(database, _TARGET_SQL, {"race_code": race_code}, disable_jit=True)
        if not cards:
            return BloodlineScoreboardOutput(race_code=race_code, scoreboard=[])

        first = cards[0]
        target_date = first["race_date"]
        distance = int(first["distance_meters"])
        distance_min = max(800, distance - 200)
        distance_max = distance + 200
        surface = surface_from_track(first.get("track_code"), first.get("track_name"))

        parsed_entries: list[dict[str, object]] = []
        sire_ids: set[str] = set()
        bms_ids: set[str] = set()

        for card in cards:
            unpacked = unpack_pedigree(card.get("pedigree_three_generations"))
            sire = ancestor_by_relation(unpacked, "sire")
            dam = ancestor_by_relation(unpacked, "dam")
            bms = ancestor_by_relation(unpacked, "dam_sire")
            sire_id = clean_breeding_id(sire.get("ancestor_breeding_id")) if sire else None
            bms_id = clean_breeding_id(bms.get("ancestor_breeding_id")) if bms else None
            if sire_id:
                sire_ids.add(sire_id)
            if bms_id:
                bms_ids.add(bms_id)
            parsed_entries.append(
                {
                    "race_code": race_code,
                    "horse_number": int(card["horse_number"]),
                    "horse_id": str(card["horse_id"]),
                    "horse_name": clean_whitespace(card.get("horse_name")),
                    "sire_name": str(sire["ancestor_name"]) if sire and sire.get("ancestor_name") else None,
                    "sire_breeding_id": sire_id,
                    "dam_name": str(dam["ancestor_name"]) if dam and dam.get("ancestor_name") else None,
                    "dam_sire_name": str(bms["ancestor_name"]) if bms and bms.get("ancestor_name") else None,
                    "dam_sire_breeding_id": bms_id,
                    "inbreeding_3gen": detect_inbreeding_3gen(unpacked),
                }
            )

        relatives = (
            await fetch_rows(
                database,
                _RELATIVE_SQL,
                {"sire_ids": sorted(sire_ids) or ["__none__"], "bms_ids": sorted(bms_ids) or ["__none__"]},
                disable_jit=True,
            )
            if (sire_ids or bms_ids)
            else []
        )

        links: list[dict[str, str]] = []
        for entry in parsed_entries:
            hid = str(entry["horse_id"])
            sid = entry["sire_breeding_id"]
            bid = entry["dam_sire_breeding_id"]
            for rel in relatives:
                rel_hid = str(rel["horse_id"])
                if rel_hid == hid:
                    continue
                if sid and clean_breeding_id(rel.get("sire_id")) == sid:
                    links.append({"family_key": f"{hid}:sire:{sid}", "horse_id": rel_hid})
                if bid and clean_breeding_id(rel.get("bms_id")) == bid:
                    links.append({"family_key": f"{hid}:bms:{bid}", "horse_id": rel_hid})

        stats_by_key: dict[str, dict[str, object]] = {}
        if links:
            stats_rows = await fetch_rows(
                database,
                _STATS_SQL,
                {
                    "race_code": race_code,
                    "target_date": target_date,
                    "surface": surface,
                    "distance_min": distance_min,
                    "distance_max": distance_max,
                    "links": json.dumps(links),
                    "relative_horse_ids": sorted({link["horse_id"] for link in links}),
                },
                disable_jit=True,
            )
            for row in stats_rows:
                stats_by_key[str(row["family_key"])] = dict(row)

        baseline_rows = await fetch_rows(
            database,
            _BASELINE_SQL,
            {
                "race_code": race_code,
                "target_date": target_date,
                "distance_min": distance_min,
                "distance_max": distance_max,
                "surface": surface,
            },
            disable_jit=True,
        )
        baseline = baseline_rows[0] if baseline_rows else {}
        ref_win = float(baseline["win_rate"]) if baseline.get("win_rate") is not None else None
        ref_top3 = float(baseline["top3_rate"]) if baseline.get("top3_rate") is not None else None

        items: list[BloodlineScoreboardItem] = []
        for entry in parsed_entries:
            hid = str(entry["horse_id"])
            sid = entry["sire_breeding_id"]
            bid = entry["dam_sire_breeding_id"]
            sire_stats = stats_by_key.get(f"{hid}:sire:{sid}", {}) if sid else {}
            bms_stats = stats_by_key.get(f"{hid}:bms:{bid}", {}) if bid else {}

            s_starts = int(sire_stats.get("course_starts") or 0)
            s_wins = int(sire_stats.get("course_wins") or 0)
            s_top3 = int(sire_stats.get("course_top3") or 0)
            s_wet_starts = int(sire_stats.get("wet_starts") or 0)
            s_wet_top3 = int(sire_stats.get("wet_top3") or 0)

            b_starts = int(bms_stats.get("course_starts") or 0)
            b_wins = int(bms_stats.get("course_wins") or 0)
            b_top3 = int(bms_stats.get("course_top3") or 0)

            s_raw_win, s_shrunk_win = _shrink_rate(s_wins, s_starts, ref_win)
            s_raw_top3, s_shrunk_top3 = _shrink_rate(s_top3, s_starts, ref_top3)
            _, b_shrunk_top3 = _shrink_rate(b_top3, b_starts, ref_top3)
            b_raw_top3 = round(b_top3 / b_starts, 4) if b_starts > 0 else None
            s_wet_top3_rate = round(s_wet_top3 / s_wet_starts, 4) if s_wet_starts > 0 else None

            if s_shrunk_top3 is not None and b_shrunk_top3 is not None:
                aptitude_score = round(0.65 * s_shrunk_top3 + 0.35 * b_shrunk_top3, 4)
            else:
                aptitude_score = s_shrunk_top3 if s_shrunk_top3 is not None else b_shrunk_top3

            items.append(
                BloodlineScoreboardItem(
                    **entry,
                    sire_course_starts=s_starts,
                    sire_course_wins=s_wins,
                    sire_course_top3=s_top3,
                    sire_sample_horses=int(sire_stats.get("course_sample_horses") or 0),
                    sire_raw_win_rate=s_raw_win,
                    sire_shrunk_win_rate=s_shrunk_win,
                    sire_raw_top3_rate=s_raw_top3,
                    sire_shrunk_top3_rate=s_shrunk_top3,
                    bms_course_starts=b_starts,
                    bms_course_wins=b_wins,
                    bms_course_top3=b_top3,
                    bms_sample_horses=int(bms_stats.get("course_sample_horses") or 0),
                    bms_raw_top3_rate=b_raw_top3,
                    bms_shrunk_top3_rate=b_shrunk_top3,
                    sire_wet_starts=s_wet_starts,
                    sire_wet_top3=s_wet_top3,
                    sire_wet_top3_rate=s_wet_top3_rate,
                    pedigree_aptitude_score=aptitude_score,
                )
            )

        items.sort(
            key=lambda item: (
                item.pedigree_aptitude_score is None,
                -(item.pedigree_aptitude_score or 0.0),
                item.horse_number,
            )
        )
        return BloodlineScoreboardOutput(
            race_code=race_code,
            surface=surface,
            distance_range=[distance_min, distance_max],
            reference_win_rate=round(ref_win, 4) if ref_win is not None else None,
            reference_top3_rate=round(ref_top3, 4) if ref_top3 is not None else None,
            scoreboard=items[:capped_limit],
        )

    return bloodline_scoreboard
