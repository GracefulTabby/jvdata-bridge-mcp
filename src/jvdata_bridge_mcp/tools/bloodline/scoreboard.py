"""出走馬の父系・母父系統、5代クロス、ニックス、同場・道悪適性を集計する血統スコアボードMCPツール。"""

from __future__ import annotations

from typing import Annotated, Callable

from pydantic import BaseModel, ConfigDict, Field

from jvdata_bridge_mcp.database import JvDataDatabase
from jvdata_bridge_mcp.tools._race_boundary import before_target_race_sql
from jvdata_bridge_mcp.tools._runtime import fetch_rows
from jvdata_bridge_mcp.tools._text import clean_whitespace, surface_from_track
from jvdata_bridge_mcp.tools.bloodline._lineage import analyze_runners_5gen_and_lineage, shrink_hierarchical_rate
from jvdata_bridge_mcp.tools.bloodline._pedigree_data import (
    ancestor_by_relation,
    clean_breeding_id,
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
    sire_sub_system: str | None = Field(default=None, description="父の小系統")
    sire_major_system: str | None = Field(default=None, description="父の大系統")
    dam_name: str | None = Field(default=None, description="母馬名")
    dam_sire_name: str | None = Field(default=None, description="母父名（BMS）")
    dam_sire_breeding_id: str | None = Field(default=None, description="母父の繁殖登録番号")
    bms_sub_system: str | None = Field(default=None, description="母父の小系統")
    bms_major_system: str | None = Field(default=None, description="母父の大系統")
    inbreeding_3gen: list[str] = Field(default_factory=list, description="3代以内インブリード")
    inbreeding_5gen: list[str] = Field(default_factory=list, description="5代以内の最小共通祖先クロス")
    full_sibling_crosses: list[str] = Field(default_factory=list, description="全きょうだいクロス")
    inbreeding_coefficient_5gen: float = Field(default=0.0, description="5代近交係数")
    mating_structure: str = Field(default="outcross", description="配合構造（緊張と緩和）")
    sire_course_starts: int = Field(default=0, description="父産駒の同走路±200m出走数（対象馬除外）")
    sire_course_wins: int = Field(default=0, description="父産駒の同走路±200m勝利数")
    sire_course_top3: int = Field(default=0, description="父産駒の同走路±200m 3着以内数")
    sire_sample_horses: int = Field(default=0, description="父産駒の集計対象頭数")
    sire_raw_win_rate: float | None = Field(default=None, description="父産駒の勝率（0〜1）")
    sire_shrunk_win_rate: float | None = Field(default=None, description="父産駒の縮小推定勝率（0〜1）")
    sire_raw_top3_rate: float | None = Field(default=None, description="父産駒の複勝率（0〜1）")
    sire_shrunk_top3_rate: float | None = Field(default=None, description="父産駒の縮小推定複勝率（0〜1）")
    sire_venue_starts: int = Field(default=0, description="父産駒の同競馬場・同走路材質出走数（対象馬除外）")
    sire_venue_top3: int = Field(default=0, description="父産駒の同競馬場・同走路材質3着以内数")
    sire_venue_shrunk_top3_rate: float | None = Field(
        default=None, description="父産駒の同競馬場・同走路材質縮小複勝率（0〜1）"
    )
    bms_course_starts: int = Field(default=0, description="母父産駒の同走路±200m出走数（対象馬除外）")
    bms_course_wins: int = Field(default=0, description="母父産駒の同走路±200m勝利数")
    bms_course_top3: int = Field(default=0, description="母父産駒の同走路±200m 3着以内数")
    bms_sample_horses: int = Field(default=0, description="母父産駒の集計対象頭数")
    bms_raw_top3_rate: float | None = Field(default=None, description="母父産駒の複勝率（0〜1）")
    bms_shrunk_top3_rate: float | None = Field(default=None, description="母父産駒の縮小推定複勝率（0〜1）")
    nick_starts: int = Field(default=0, description="父×母父大系統ニックスの同走路±200m出走数（対象馬除外）")
    nick_top3: int = Field(default=0, description="父×母父大系統ニックスの同走路±200m 3着以内数")
    nick_raw_top3_rate: float | None = Field(default=None, description="父×母父大系統ニックスの複勝率（0〜1）")
    nick_shrunk_top3_rate: float | None = Field(
        default=None, description="父縮小率を事前分布に15走階層縮小したニックス複勝率（0〜1）"
    )
    nick_lift: float | None = Field(
        default=None, description="ニックス相乗差分（nick_shrunk_top3_rate - sire_shrunk_top3_rate）"
    )
    sire_wet_starts: int = Field(default=0, description="父産駒の同走路・道悪（稍重〜不良）出走数")
    sire_wet_top3: int = Field(default=0, description="父産駒の同走路・道悪3着以内数")
    sire_wet_top3_rate: float | None = Field(default=None, description="父産駒の同走路・道悪複勝率（0〜1）")
    sire_wet_shrunk_top3_rate: float | None = Field(default=None, description="父産駒の同走路・道悪縮小複勝率（0〜1）")
    pedigree_aptitude_score: float | None = Field(
        default=None,
        description="父距離40%+ニックス15%+父同場10%+母父距離35%の階層縮小推定複勝率に基づく記述適性指標",
    )


class BloodlineScoreboardOutput(BaseModel):
    """対象レースの出走馬別血統適性スコアボード。"""

    race_code: str = Field(default="", description="レースコード")
    venue_code: str | None = Field(default=None, description="対象競馬場コード")
    surface: str | None = Field(default=None, description="対象走路材質")
    distance_range: list[int] = Field(default_factory=list, description="集計対象の距離範囲（±200m）")
    reference_win_rate: float | None = Field(default=None, description="同条件JRA基準勝率")
    reference_top3_rate: float | None = Field(default=None, description="同条件JRA基準複勝率")
    result_policy: str = "complete_official_or_provisional; provisional_can_be_revised"
    score_semantics: str = (
        "descriptive_hierarchical_pedigree_aptitude; target_horse_excluded; "
        "0.40*sire_shrunk_top3+0.15*nick_shrunk_top3+0.10*sire_venue_shrunk_top3+0.35*bms_shrunk_top3"
    )
    scoreboard: list[BloodlineScoreboardItem] = Field(description="出走馬別の血統適性一覧")


_TARGET_SQL = """
WITH target_cards AS MATERIALIZED (
    SELECT DISTINCT ON (c.horse_number)
        c.race_id AS race_code,
        c.horse_number,
        c.horse_id,
        c.horse_name,
        r.race_date,
        r.venue_code,
        r.distance_meters,
        r.track_code,
        r.track_name
    FROM jv_mart.race_cards AS c
    JOIN jv_data.races AS r ON r.race_id = c.race_id
    WHERE c.race_id = :race_code
      AND c.horse_number IS NOT NULL
    ORDER BY c.horse_number, c.horse_id
), target_horses AS MATERIALIZED (
    SELECT h.horse_id, h.pedigree_three_generations
    FROM jv_data.horses AS h
    WHERE h.horse_id = ANY(ARRAY(SELECT horse_id FROM target_cards WHERE horse_id IS NOT NULL))
)
SELECT
    tc.*,
    th.pedigree_three_generations
FROM target_cards AS tc
LEFT JOIN target_horses AS th ON th.horse_id = tc.horse_id
ORDER BY tc.horse_number, tc.horse_id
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
WITH matched_runs AS MATERIALIZED (
    SELECT
        h.horse_id,
        h.race_id,
        h.venue_code,
        h.distance_meters,
        h.finish_position,
        h.horse_id = ANY(:sire_relative_ids) AS is_sire_rel
    FROM jv_mart.horse_runs AS h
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
      AND (
          h.distance_meters BETWEEN :distance_min AND :distance_max
          OR h.horse_id = ANY(:sire_relative_ids)
      )
), race_grounds AS MATERIALIZED (
    SELECT
        r.race_id,
        CASE WHEN :surface = 'turf' THEN r.turf_condition_name ELSE r.dirt_condition_name END
            IN ('稍重', '重', '不良') AS is_wet
    FROM jv_data.races AS r
    WHERE r.race_id = ANY(ARRAY(SELECT DISTINCT race_id FROM matched_runs WHERE is_sire_rel))
)
SELECT
    mr.horse_id,
    COUNT(*) FILTER (WHERE mr.distance_meters BETWEEN :distance_min AND :distance_max)::bigint AS course_starts,
    COUNT(*) FILTER (WHERE mr.distance_meters BETWEEN :distance_min AND :distance_max AND mr.finish_position = 1)::bigint
        AS course_wins,
    COUNT(*) FILTER (
        WHERE mr.distance_meters BETWEEN :distance_min AND :distance_max AND mr.finish_position BETWEEN 1 AND 3
    )::bigint AS course_top3,
    COUNT(*) FILTER (WHERE mr.is_sire_rel AND mr.venue_code = :venue_code)::bigint AS venue_starts,
    COUNT(*) FILTER (WHERE mr.is_sire_rel AND mr.venue_code = :venue_code AND mr.finish_position BETWEEN 1 AND 3)::bigint
        AS venue_top3,
    COUNT(*) FILTER (WHERE mr.is_sire_rel AND rg.is_wet IS TRUE)::bigint AS wet_starts,
    COUNT(*) FILTER (WHERE mr.is_sire_rel AND rg.is_wet IS TRUE AND mr.finish_position BETWEEN 1 AND 3)::bigint
        AS wet_top3
FROM matched_runs AS mr
LEFT JOIN race_grounds AS rg ON mr.is_sire_rel AND rg.race_id = mr.race_id
GROUP BY mr.horse_id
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
_NICK_PRIOR_STARTS = 15


def _shrink_rate(successes: int, starts: int, reference: float | None) -> tuple[float | None, float | None]:
    return shrink_hierarchical_rate(successes, starts, reference, prior_starts=_PRIOR_STARTS)


def _new_bucket() -> dict[str, int]:
    return {
        "course_starts": 0,
        "course_sample_horses": 0,
        "course_wins": 0,
        "course_top3": 0,
        "venue_starts": 0,
        "venue_top3": 0,
        "wet_starts": 0,
        "wet_top3": 0,
    }


def _accumulate(bucket: dict[str, int], row: dict[str, object]) -> None:
    c_starts = int(row.get("course_starts") or 0)
    bucket["course_starts"] += c_starts
    if c_starts > 0:
        bucket["course_sample_horses"] += 1
    bucket["course_wins"] += int(row.get("course_wins") or 0)
    bucket["course_top3"] += int(row.get("course_top3") or 0)
    bucket["venue_starts"] += int(row.get("venue_starts") or 0)
    bucket["venue_top3"] += int(row.get("venue_top3") or 0)
    bucket["wet_starts"] += int(row.get("wet_starts") or 0)
    bucket["wet_top3"] += int(row.get("wet_top3") or 0)


def build_bloodline_scoreboard_tool(database: JvDataDatabase) -> Callable[..., object]:
    """共有read-only DBを注入したbloodline_scoreboard関数を作る。"""

    async def bloodline_scoreboard(race_code: RaceCode, limit: Limit = 100) -> BloodlineScoreboardOutput:
        """対象レース出走馬の父系・母父系統、5代クロス、ニックス、同場・道悪適性を一覧する。

        各出走馬の父母・母父、JRA-VAN公式系統（大系統・小系統）、5代最小共通祖先クロス・配合構造と、
        対象馬自身を除いた父産駒・母父産駒・父×母父大系統ニックスの同走路・同距離帯（±200m）実績、
        同競馬場実績、道悪実績を経験ベイズ階層縮小推定付きで返す。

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
        venue_code = str(first.get("venue_code") or race_code[8:10])
        distance = int(first["distance_meters"])
        distance_min = max(800, distance - 200)
        distance_max = distance + 200
        surface = surface_from_track(first.get("track_code"), first.get("track_name"))

        parsed_entries: list[dict[str, object]] = []
        unpacked_by_hid: dict[str, list[dict[str, object]]] = {}
        sire_ids: set[str] = set()
        bms_ids: set[str] = set()

        for card in cards:
            hid = str(card["horse_id"])
            unpacked = unpack_pedigree(card.get("pedigree_three_generations"))
            unpacked_by_hid[hid] = unpacked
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
                    "horse_id": hid,
                    "horse_name": clean_whitespace(card.get("horse_name")),
                    "sire_name": str(sire["ancestor_name"]) if sire and sire.get("ancestor_name") else None,
                    "sire_breeding_id": sire_id,
                    "dam_name": str(dam["ancestor_name"]) if dam and dam.get("ancestor_name") else None,
                    "dam_sire_name": str(bms["ancestor_name"]) if bms and bms.get("ancestor_name") else None,
                    "dam_sire_breeding_id": bms_id,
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

        # 父産駒の母父IDも一括解決することで、父×母父大系統ニックスを追加SQLなしで集計する。
        sire_progeny_bms_ids: set[str] = set()
        target_hids = {str(e["horse_id"]) for e in parsed_entries}
        relative_horse_ids: set[str] = set()
        sire_relative_ids: set[str] = set()
        normalized_relatives: list[tuple[str, str | None, str | None]] = []
        for rel in relatives:
            rel_hid = str(rel["horse_id"])
            rel_sid = clean_breeding_id(rel.get("sire_id"))
            rel_bid = clean_breeding_id(rel.get("bms_id"))
            normalized_relatives.append((rel_hid, rel_sid, rel_bid))
            eligible_rel = len(target_hids) > 1 or rel_hid not in target_hids
            if (rel_sid in sire_ids or rel_bid in bms_ids) and eligible_rel:
                relative_horse_ids.add(rel_hid)
            if rel_sid in sire_ids:
                if eligible_rel:
                    sire_relative_ids.add(rel_hid)
                if rel_bid:
                    sire_progeny_bms_ids.add(rel_bid)

        _, summary_by_hid, lineages = await analyze_runners_5gen_and_lineage(
            database,
            unpacked_by_hid,
            extra_stallion_ids=sire_progeny_bms_ids,
        )

        per_horse_stats: dict[str, dict[str, object]] = {}
        if relative_horse_ids:
            stats_rows = await fetch_rows(
                database,
                _STATS_SQL,
                {
                    "race_code": race_code,
                    "target_date": target_date,
                    "venue_code": venue_code,
                    "surface": surface,
                    "distance_min": distance_min,
                    "distance_max": distance_max,
                    "relative_horse_ids": sorted(relative_horse_ids),
                    "sire_relative_ids": sorted(sire_relative_ids) or ["__none__"],
                },
                disable_jit=True,
            )
            for row in stats_rows:
                per_horse_stats[str(row["horse_id"])] = dict(row)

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
            sire_lin = lineages.get(str(sid)) if sid else None
            bms_lin = lineages.get(str(bid)) if bid else None
            bms_major_code = bms_lin.major_system_code if bms_lin else None
            ped_summary = summary_by_hid[hid]

            sire_bucket = _new_bucket()
            bms_bucket = _new_bucket()
            nick_bucket = _new_bucket()

            for rel_hid, rel_sid, rel_bid in normalized_relatives:
                if rel_hid == hid:
                    continue
                stat_row = per_horse_stats.get(rel_hid)
                if not stat_row:
                    continue
                if sid and rel_sid == sid:
                    _accumulate(sire_bucket, stat_row)
                    if bms_major_code and rel_bid:
                        rel_bms_lin = lineages.get(rel_bid)
                        if rel_bms_lin and rel_bms_lin.major_system_code == bms_major_code:
                            _accumulate(nick_bucket, stat_row)
                if bid and rel_bid == bid:
                    _accumulate(bms_bucket, stat_row)

            s_starts = sire_bucket["course_starts"]
            s_wins = sire_bucket["course_wins"]
            s_top3 = sire_bucket["course_top3"]
            s_venue_starts = sire_bucket["venue_starts"]
            s_venue_top3 = sire_bucket["venue_top3"]
            s_wet_starts = sire_bucket["wet_starts"]
            s_wet_top3 = sire_bucket["wet_top3"]

            b_starts = bms_bucket["course_starts"]
            b_wins = bms_bucket["course_wins"]
            b_top3 = bms_bucket["course_top3"]

            n_starts = nick_bucket["course_starts"]
            n_top3 = nick_bucket["course_top3"]

            s_raw_win, s_shrunk_win = _shrink_rate(s_wins, s_starts, ref_win)
            s_raw_top3, s_shrunk_top3 = _shrink_rate(s_top3, s_starts, ref_top3)
            _, s_venue_shrunk_top3 = _shrink_rate(s_venue_top3, s_venue_starts, s_shrunk_top3 or ref_top3)
            s_wet_top3_rate, s_wet_shrunk_top3 = _shrink_rate(s_wet_top3, s_wet_starts, ref_top3)
            b_raw_top3, b_shrunk_top3 = _shrink_rate(b_top3, b_starts, ref_top3)
            n_raw_top3, n_shrunk_top3 = shrink_hierarchical_rate(
                n_top3,
                n_starts,
                s_shrunk_top3 if s_shrunk_top3 is not None else ref_top3,
                prior_starts=_NICK_PRIOR_STARTS,
            )
            nick_lift = (
                round(n_shrunk_top3 - s_shrunk_top3, 4)
                if n_shrunk_top3 is not None and s_shrunk_top3 is not None
                else None
            )

            eff_sire = s_shrunk_top3 if s_shrunk_top3 is not None else ref_top3
            eff_bms = b_shrunk_top3 if b_shrunk_top3 is not None else ref_top3
            if (
                (s_shrunk_top3 is not None or b_shrunk_top3 is not None)
                and eff_sire is not None
                and eff_bms is not None
            ):
                eff_nick = n_shrunk_top3 if n_shrunk_top3 is not None else eff_sire
                eff_venue = s_venue_shrunk_top3 if s_venue_shrunk_top3 is not None else eff_sire
                aptitude_score = round(
                    0.40 * eff_sire + 0.15 * eff_nick + 0.10 * eff_venue + 0.35 * eff_bms,
                    4,
                )
            else:
                aptitude_score = s_shrunk_top3 if s_shrunk_top3 is not None else b_shrunk_top3

            items.append(
                BloodlineScoreboardItem(
                    **entry,
                    sire_sub_system=sire_lin.sub_system_name if sire_lin else None,
                    sire_major_system=sire_lin.major_system_name if sire_lin else None,
                    bms_sub_system=bms_lin.sub_system_name if bms_lin else None,
                    bms_major_system=bms_lin.major_system_name if bms_lin else None,
                    inbreeding_3gen=ped_summary.inbreeding_3gen,
                    inbreeding_5gen=ped_summary.inbreeding_5gen,
                    full_sibling_crosses=ped_summary.full_sibling_crosses,
                    inbreeding_coefficient_5gen=ped_summary.inbreeding_coefficient_5gen,
                    mating_structure=ped_summary.mating_structure,
                    sire_course_starts=s_starts,
                    sire_course_wins=s_wins,
                    sire_course_top3=s_top3,
                    sire_sample_horses=sire_bucket["course_sample_horses"],
                    sire_raw_win_rate=s_raw_win,
                    sire_shrunk_win_rate=s_shrunk_win,
                    sire_raw_top3_rate=s_raw_top3,
                    sire_shrunk_top3_rate=s_shrunk_top3,
                    sire_venue_starts=s_venue_starts,
                    sire_venue_top3=s_venue_top3,
                    sire_venue_shrunk_top3_rate=s_venue_shrunk_top3,
                    bms_course_starts=b_starts,
                    bms_course_wins=b_wins,
                    bms_course_top3=b_top3,
                    bms_sample_horses=bms_bucket["course_sample_horses"],
                    bms_raw_top3_rate=b_raw_top3,
                    bms_shrunk_top3_rate=b_shrunk_top3,
                    nick_starts=n_starts,
                    nick_top3=n_top3,
                    nick_raw_top3_rate=n_raw_top3,
                    nick_shrunk_top3_rate=n_shrunk_top3,
                    nick_lift=nick_lift,
                    sire_wet_starts=s_wet_starts,
                    sire_wet_top3=s_wet_top3,
                    sire_wet_top3_rate=s_wet_top3_rate,
                    sire_wet_shrunk_top3_rate=s_wet_shrunk_top3,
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
            venue_code=venue_code or None,
            surface=surface,
            distance_range=[distance_min, distance_max],
            reference_win_rate=round(ref_win, 4) if ref_win is not None else None,
            reference_top3_rate=round(ref_top3, 4) if ref_top3 is not None else None,
            scoreboard=items[:capped_limit],
        )

    return bloodline_scoreboard
