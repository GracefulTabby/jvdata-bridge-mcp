"""血統（父・母・母父・ニックス・5代クロス・系統）と距離適性の傾向を直接SQLで集計するMCPツール。"""

from __future__ import annotations

import json
from typing import Annotated, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field

from jvdata_bridge_mcp.database import JvDataDatabase
from jvdata_bridge_mcp.tools._race_boundary import before_target_race_sql
from jvdata_bridge_mcp.tools._runtime import fetch_rows
from jvdata_bridge_mcp.tools._text import clean_whitespace
from jvdata_bridge_mcp.tools.bloodline._lineage import analyze_runners_5gen_and_lineage, shrink_hierarchical_rate
from jvdata_bridge_mcp.tools.bloodline._pedigree_data import (
    ancestor_by_relation,
    clean_breeding_id,
    unpack_pedigree,
)

RaceCode = Annotated[str, Field(description="対象レースを識別する16桁のレースコード")]
GroundFilter = Annotated[
    Literal["", "良", "稍重", "重", "不良"], Field(description="馬場状態フィルター。空文字は全馬場")
]


class BloodlineDistanceBiasItem(BaseModel):
    """血統祖先と距離別成績の1件。"""

    model_config = ConfigDict(extra="forbid")

    horse_number: int | None = Field(default=None, description="馬番")
    horse_id: str = Field(description="競走馬ID")
    horse_name: str | None = Field(default=None, description="馬名")
    ancestor_name: str | None = Field(default=None, description="祖先名")
    ancestor_breeding_id: str | None = None
    ancestor_sub_system: str | None = Field(default=None, description="祖先の小系統（種牡馬の場合）")
    ancestor_major_system: str | None = Field(default=None, description="祖先の大系統（種牡馬の場合）")
    family_scope: str = "unknown"
    target_excluded: bool = True
    sample_horses: int = 0
    track_type: str | None = None
    distance_min: int | None = None
    distance_max: int | None = None
    horse_age: int | None = None
    ground: str | None = None
    first_stored_run_only: bool = False
    evidence_start_date: str | None = None
    evidence_end_date: str | None = None
    raw_win_rate: float | None = None
    shrunk_win_rate: float | None = None
    reference_win_rate: float | None = None
    raw_top3_rate: float | None = Field(default=None, description="複勝率（0〜1）")
    shrunk_top3_rate: float | None = Field(default=None, description="縮小推定複勝率（0〜1）")
    reference_top3_rate: float | None = Field(default=None, description="基準複勝率（0〜1）")
    reference_scope: str = "same_surface_distance_range; all_ages_all_ground; stored_JRA"
    shrinkage_prior_starts: int = 20
    uncertainty: str = "descriptive_family_statistics; not_individual_ability; stored_jra_only"
    distance_meters: int | None = Field(default=None, description="距離。m")
    starts: int = Field(description="出走数")
    wins: int = Field(description="勝利数")
    top3_finishes: int = Field(description="3着以内数")
    average_finish_position: float | None = Field(default=None, description="平均着順")


class RunnerPedigreeSummary(BaseModel):
    """出走馬ごとの父系・母父系統、5代クロス構造、父×母父大系統ニックス要約。"""

    model_config = ConfigDict(extra="forbid")

    horse_number: int | None = Field(default=None, description="馬番")
    horse_id: str = Field(description="競走馬ID")
    horse_name: str | None = Field(default=None, description="馬名")
    sire_name: str | None = Field(default=None, description="父馬名")
    sire_sub_system: str | None = Field(default=None, description="父の小系統")
    sire_major_system: str | None = Field(default=None, description="父の大系統")
    dam_sire_name: str | None = Field(default=None, description="母父名（BMS）")
    bms_sub_system: str | None = Field(default=None, description="母父の小系統")
    bms_major_system: str | None = Field(default=None, description="母父の大系統")
    inbreeding_3gen: list[str] = Field(default_factory=list, description="3代以内インブリード")
    inbreeding_5gen: list[str] = Field(default_factory=list, description="5代以内の最小共通祖先クロス")
    full_sibling_crosses: list[str] = Field(default_factory=list, description="全きょうだいクロス")
    inbreeding_coefficient_5gen: float = Field(default=0.0, description="5代近交係数")
    mating_structure: str = Field(default="outcross", description="配合構造（緊張と緩和）")
    nick_starts: int = Field(default=0, description="父×母父大系統ニックスの同条件出走数（対象馬除外）")
    nick_top3: int = Field(default=0, description="父×母父大系統ニックスの同条件3着以内数")
    nick_shrunk_top3_rate: float | None = Field(default=None, description="階層縮小ニックス複勝率（0〜1）")
    nick_lift: float | None = Field(default=None, description="父基準とのニックス複勝率差分")


class BloodlineDistanceBiasOutput(BaseModel):
    """対象出走馬の血統祖先距離別成績および出走馬別5代配合・系統・ニックス要約。"""

    result_policy: str = "complete_official_or_provisional; provisional_can_be_revised"

    biases: list[BloodlineDistanceBiasItem] = Field(description="血統祖先の距離別成績")
    runner_pedigrees: list[RunnerPedigreeSummary] = Field(
        default_factory=list,
        description="出走馬別の父系・母父系統、5代クロス構造、父×母父大系統ニックス要約",
    )


_TARGET_SQL = """
SELECT DISTINCT ON (c.horse_number) c.horse_number,c.horse_id,c.horse_name,c.race_date,c.distance_meters,
    CASE WHEN c.track_name LIKE '%障害%' THEN 'jump' WHEN c.track_name LIKE '%芝%' THEN 'turf' ELSE 'dirt' END AS surface
FROM jv_mart.race_cards c WHERE c.race_id = :race_code

ORDER BY c.horse_number
"""
_PARENT_SQL = """
SELECT horse_id,pedigree_three_generations FROM jv_data.horses WHERE horse_id = ANY(:horse_ids)
"""
_RELATIVE_SQL = """
SELECT horse_id,
    pedigree_three_generations -> 0 ->> 'f018_a' AS sire_id,
    pedigree_three_generations -> 1 ->> 'f018_a' AS dam_id,
    pedigree_three_generations -> 4 ->> 'f018_a' AS bms_id
FROM jv_data.horses
WHERE pedigree_three_generations -> 0 ->> 'f018_a' = ANY(:ancestor_ids)
   OR pedigree_three_generations -> 1 ->> 'f018_a' = ANY(:ancestor_ids)
   OR pedigree_three_generations -> 4 ->> 'f018_a' = ANY(:ancestor_ids)
"""
_SQL = f"""
WITH links AS MATERIALIZED (
 SELECT DISTINCT family_key, horse_id
 FROM jsonb_to_recordset(CAST(:links AS jsonb)) AS x(family_key text, horse_id text)
), scope_runs AS MATERIALIZED (
 SELECT
     h.horse_id,
     h.race_id,
     h.race_date,
     h.finish_position,
     CASE WHEN :ground = '' THEN NULL ELSE (SELECT CASE WHEN h.track_name LIKE '%芝%'
         THEN r.turf_condition_name ELSE r.dirt_condition_name END FROM jv_data.races r
         WHERE r.race_id = h.race_id LIMIT 1) END AS ground,
     CASE WHEN CAST(:horse_age AS int) IS NULL THEN NULL ELSE (SELECT c.horse_age FROM jv_mart.race_cards c
         WHERE c.race_id = h.race_id AND c.horse_id = h.horse_id LIMIT 1) END AS horse_age
 FROM jv_mart.horse_runs h WHERE h.horse_id = ANY(:relative_horse_ids)
   AND {before_target_race_sql("h", "CAST(:target_date AS date)")}
   AND (h.is_final_result IS TRUE OR h.result_status_code='provisional_complete') AND h.is_complete_result IS TRUE AND h.is_starter IS TRUE
   AND h.venue_code BETWEEN '01' AND '10'
   AND h.distance_meters BETWEEN :distance_min AND :distance_max
   AND CASE WHEN h.track_name LIKE '%障害%' THEN 'jump' WHEN h.track_name LIKE '%芝%' THEN 'turf' ELSE 'dirt' END = :surface
), per_horse AS MATERIALIZED (
 SELECT
     h.horse_id,
     COUNT(*)::bigint AS starts,
     COUNT(*) FILTER (WHERE h.finish_position = 1)::bigint AS wins,
     COUNT(*) FILTER (WHERE h.finish_position BETWEEN 1 AND 3)::bigint AS top3_finishes,
     COALESCE(SUM(h.finish_position), 0)::double precision AS finish_sum,
     COUNT(h.finish_position)::bigint AS finish_cnt,
     MIN(h.race_date) AS min_date,
     MAX(h.race_date) AS max_date
 FROM scope_runs h
 WHERE (:ground = '' OR h.ground = :ground)
   AND (CAST(:horse_age AS int) IS NULL OR h.horse_age = :horse_age)
   AND (:first_stored_run_only = FALSE OR NOT EXISTS (SELECT 1 FROM jv_mart.horse_runs older
       WHERE older.horse_id = h.horse_id AND older.race_date < h.race_date
         AND older.venue_code BETWEEN '01' AND '10' AND (older.is_final_result IS TRUE OR older.result_status_code='provisional_complete') AND older.is_complete_result IS TRUE AND older.is_starter IS TRUE))
 GROUP BY h.horse_id
)
SELECT
    l.family_key,
    COALESCE(SUM(ph.starts), 0)::bigint AS starts,
    COUNT(*) FILTER (WHERE ph.starts > 0)::bigint AS sample_horses,
    COALESCE(SUM(ph.wins), 0)::bigint AS wins,
    COALESCE(SUM(ph.top3_finishes), 0)::bigint AS top3_finishes,
    SUM(ph.finish_sum) / NULLIF(SUM(ph.finish_cnt), 0) AS average_finish_position,
    MIN(ph.min_date) AS evidence_start_date,
    MAX(ph.max_date) AS evidence_end_date
FROM links l JOIN per_horse ph ON ph.horse_id = l.horse_id GROUP BY l.family_key
"""
_BASELINE_SQL = f"""
SELECT
    COUNT(*)::float / NULLIF(SUM(starters),0) AS rate,
    SUM(LEAST(3, starters))::float / NULLIF(SUM(starters),0) AS top3_rate
FROM jv_data.races baseline_race
WHERE {before_target_race_sql("baseline_race", "CAST(:target_date AS date)")} AND is_complete_result IS TRUE AND starters > 0
  AND venue_code BETWEEN '01' AND '10'
  AND distance_meters BETWEEN :distance_min AND :distance_max
  AND CASE WHEN track_name LIKE '%障害%' THEN 'jump' WHEN track_name LIKE '%芝%' THEN 'turf' ELSE 'dirt' END = :surface
"""


def build_bloodline_distance_bias_tool(database: JvDataDatabase) -> Callable[..., object]:
    """共有read-only DBを注入したbloodline_distance_bias関数を作る。"""

    async def bloodline_distance_bias(
        race_code: RaceCode,
        distance_tolerance: int = 200,
        horse_age: int | None = None,
        ground: GroundFilter = "",
        first_stored_run_only: bool = False,
    ) -> BloodlineDistanceBiasOutput:
        """対象レースの血統（父・母・母父・5代クロス・系統・ニックス）と距離適性の傾向を分析する。

        父産駒・母父産駒（BMS）・同母馬・父×母父大系統ニックスの実出走を集計し、対象馬自身を除く。
        同走路・指定距離範囲、年齢・馬場・保存履歴の初走に絞れる。
        first_stored_run_onlyは生涯初出走や新馬戦の保証ではない。
        縮小率は同走路距離の基準率へ20走分（ニックスは父縮小率へ15走分）縮小した記述値で、
        個体の能力や勝率ではない。

        Args:
            race_code: 対象レースのレースコード。

        Returns:
            血統祖先・距離別の成績および出走馬別5代配合・系統・ニックス要約。
        """

        if not 0 <= distance_tolerance <= 2000:
            raise ValueError("distance_tolerance must be between 0 and 2000")
        cards = await fetch_rows(database, _TARGET_SQL, {"race_code": race_code}, disable_jit=True)
        if not cards:
            return BloodlineDistanceBiasOutput(biases=[], runner_pedigrees=[])
        parents = await fetch_rows(
            database, _PARENT_SQL, {"horse_ids": [c["horse_id"] for c in cards]}, disable_jit=True
        )
        pedigrees = {str(p["horse_id"]): p["pedigree_three_generations"] for p in parents}
        unpacked_by_hid = {str(c["horse_id"]): unpack_pedigree(pedigrees.get(str(c["horse_id"]))) for c in cards}

        families: dict[str, dict[str, object]] = {}
        role_slots = (
            (0, "sire", "sire_offspring"),
            (1, "dam", "maternal_siblings"),
            (4, "bms", "bms_offspring"),
        )
        sire_ids_in_race: set[str] = set()
        for c in cards:
            pedigree = pedigrees.get(str(c["horse_id"])) or []
            for index, relation, scope in role_slots:
                if len(pedigree) <= index:
                    continue
                ancestor = pedigree[index]
                ancestor_id = str(ancestor.get("f018_a") or "").strip()
                if not ancestor_id or ancestor_id == "0000000000":
                    continue
                if relation == "sire":
                    sire_ids_in_race.add(ancestor_id)
                family_key = f"{c['horse_id']}:{relation}:{ancestor_id}"
                families[family_key] = dict(
                    horse_number=c["horse_number"],
                    horse_id=c["horse_id"],
                    horse_name=clean_whitespace(c["horse_name"]),
                    ancestor_name=clean_whitespace(ancestor.get("f018_b"))
                    or str(ancestor.get("f018_b") or "").strip(),
                    ancestor_breeding_id=ancestor_id,
                    family_scope=scope,
                    distance_meters=c["distance_meters"],
                    distance_min=int(c["distance_meters"]) - distance_tolerance,
                    distance_max=int(c["distance_meters"]) + distance_tolerance,
                    track_type=c["surface"],
                    horse_age=horse_age,
                    ground=ground or None,
                    first_stored_run_only=first_stored_run_only,
                    starts=0,
                    wins=0,
                    top3_finishes=0,
                    sample_horses=0,
                )
        if not families:
            return BloodlineDistanceBiasOutput(biases=[], runner_pedigrees=[])
        relatives = await fetch_rows(
            database,
            _RELATIVE_SQL,
            {"ancestor_ids": list({r["ancestor_breeding_id"] for r in families.values()})},
            disable_jit=True,
        )

        extra_bms_ids = {
            bms_id
            for rel in relatives
            if clean_breeding_id(rel.get("sire_id")) in sire_ids_in_race
            and (bms_id := clean_breeding_id(rel.get("bms_id"))) is not None
        }
        _, summary_by_hid, lineages = await analyze_runners_5gen_and_lineage(
            database,
            unpacked_by_hid,
            extra_stallion_ids=extra_bms_ids,
        )

        for family in families.values():
            anc_id = clean_breeding_id(family.get("ancestor_breeding_id"))
            lin = lineages.get(anc_id) if anc_id else None
            if lin:
                family["ancestor_sub_system"] = lin.sub_system_name
                family["ancestor_major_system"] = lin.major_system_name

        links = []
        scope_to_key = {
            "sire_offspring": "sire_id",
            "maternal_siblings": "dam_id",
            "bms_offspring": "bms_id",
        }
        for key, family in families.items():
            parent_key = scope_to_key[str(family["family_scope"])]
            for relative in relatives:
                if (
                    relative.get(parent_key) == family["ancestor_breeding_id"]
                    and relative["horse_id"] != family["horse_id"]
                ):
                    links.append({"family_key": key, "horse_id": relative["horse_id"]})

        nick_key_by_hid: dict[str, str] = {}
        if lineages:
            for c in cards:
                hid = str(c["horse_id"])
                unpacked = unpacked_by_hid.get(hid, [])
                sire = ancestor_by_relation(unpacked, "sire")
                bms = ancestor_by_relation(unpacked, "dam_sire")
                sid = clean_breeding_id(sire.get("ancestor_breeding_id")) if sire else None
                bid = clean_breeding_id(bms.get("ancestor_breeding_id")) if bms else None
                bms_lin = lineages.get(bid) if bid else None
                bms_major = bms_lin.major_system_code if bms_lin else None
                if not sid or not bms_major:
                    continue
                nick_key = f"{hid}:nick:{sid}:{bms_major}"
                nick_key_by_hid[hid] = nick_key
                for relative in relatives:
                    if relative["horse_id"] == hid or clean_breeding_id(relative.get("sire_id")) != sid:
                        continue
                    rel_bid = clean_breeding_id(relative.get("bms_id"))
                    rel_bms_lin = lineages.get(rel_bid) if rel_bid else None
                    if rel_bms_lin and rel_bms_lin.major_system_code == bms_major:
                        links.append({"family_key": nick_key, "horse_id": relative["horse_id"]})

        first = next(iter(families.values()))
        parameters = {
            "race_code": race_code,
            "target_date": cards[0]["race_date"],
            "distance_min": first["distance_min"],
            "distance_max": first["distance_max"],
            "surface": first["track_type"],
            "horse_age": horse_age,
            "ground": ground,
            "first_stored_run_only": first_stored_run_only,
            "links": json.dumps(links),
            "relative_horse_ids": list({link["horse_id"] for link in links}),
        }
        statistics = await fetch_rows(database, _SQL, parameters, disable_jit=True) if links else []
        nick_stats: dict[str, dict[str, object]] = {}
        for row in statistics:
            key = str(row.pop("family_key"))
            if key in families:
                families[key].update(row)
            else:
                nick_stats[key] = dict(row)

        baseline = await fetch_rows(database, _BASELINE_SQL, parameters, disable_jit=True)
        reference = baseline[0].get("rate") if baseline else None
        raw_ref_top3 = baseline[0].get("top3_rate") if baseline else None
        reference_top3 = (
            float(raw_ref_top3)
            if raw_ref_top3 is not None
            else (min(1.0, 3.0 * float(reference)) if reference is not None else None)
        )
        for family in families.values():
            n, wins, top3 = int(family["starts"]), int(family["wins"]), int(family["top3_finishes"])
            family["reference_win_rate"] = reference
            family["reference_top3_rate"] = reference_top3
            family["raw_win_rate"] = wins / n if n else None
            family["shrunk_win_rate"] = (
                (wins + 20 * float(reference)) / (n + 20) if n and reference is not None else None
            )
            family["raw_top3_rate"] = round(top3 / n, 4) if n else None
            family["shrunk_top3_rate"] = (
                round((top3 + 20 * float(reference_top3)) / (n + 20), 4) if n and reference_top3 is not None else None
            )

        runner_pedigrees: list[RunnerPedigreeSummary] = []
        for c in cards:
            hid = str(c["horse_id"])
            unpacked = unpacked_by_hid.get(hid, [])
            ped_summary = summary_by_hid[hid]
            sire = ancestor_by_relation(unpacked, "sire")
            bms = ancestor_by_relation(unpacked, "dam_sire")
            sid = clean_breeding_id(sire.get("ancestor_breeding_id")) if sire else None
            bid = clean_breeding_id(bms.get("ancestor_breeding_id")) if bms else None
            sire_lin = lineages.get(sid) if sid else None
            bms_lin = lineages.get(bid) if bid else None
            sire_family = families.get(f"{hid}:sire:{sid}") if sid else None
            sire_shrunk_top3 = (
                float(sire_family["shrunk_top3_rate"])
                if sire_family and sire_family.get("shrunk_top3_rate") is not None
                else None
            )
            n_row = nick_stats.get(nick_key_by_hid.get(hid, ""), {})
            n_starts = int(n_row.get("starts") or 0)
            n_top3 = int(n_row.get("top3_finishes") or 0)
            _, n_shrunk_top3 = shrink_hierarchical_rate(
                n_top3,
                n_starts,
                sire_shrunk_top3 if sire_shrunk_top3 is not None else reference_top3,
                prior_starts=15,
            )
            nick_lift = (
                round(n_shrunk_top3 - sire_shrunk_top3, 4)
                if n_shrunk_top3 is not None and sire_shrunk_top3 is not None
                else None
            )
            runner_pedigrees.append(
                RunnerPedigreeSummary(
                    horse_number=int(c["horse_number"]) if c.get("horse_number") is not None else None,
                    horse_id=hid,
                    horse_name=clean_whitespace(c.get("horse_name")),
                    sire_name=str(sire["ancestor_name"]) if sire and sire.get("ancestor_name") else None,
                    sire_sub_system=sire_lin.sub_system_name if sire_lin else None,
                    sire_major_system=sire_lin.major_system_name if sire_lin else None,
                    dam_sire_name=str(bms["ancestor_name"]) if bms and bms.get("ancestor_name") else None,
                    bms_sub_system=bms_lin.sub_system_name if bms_lin else None,
                    bms_major_system=bms_lin.major_system_name if bms_lin else None,
                    inbreeding_3gen=ped_summary.inbreeding_3gen,
                    inbreeding_5gen=ped_summary.inbreeding_5gen,
                    full_sibling_crosses=ped_summary.full_sibling_crosses,
                    inbreeding_coefficient_5gen=ped_summary.inbreeding_coefficient_5gen,
                    mating_structure=ped_summary.mating_structure,
                    nick_starts=n_starts,
                    nick_top3=n_top3,
                    nick_shrunk_top3_rate=n_shrunk_top3,
                    nick_lift=nick_lift,
                )
            )

        return BloodlineDistanceBiasOutput(biases=list(families.values()), runner_pedigrees=runner_pedigrees)

    return bloodline_distance_bias
