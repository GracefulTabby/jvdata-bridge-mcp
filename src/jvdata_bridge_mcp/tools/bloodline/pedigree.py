"""出走馬の最大5代血統表・父系/母父系統・クロス血量・配合構造を高速取得するMCPツール。"""

from __future__ import annotations

from typing import Annotated, Callable

from pydantic import BaseModel, ConfigDict, Field

from jvdata_bridge_mcp.database import JvDataDatabase
from jvdata_bridge_mcp.tools._runtime import fetch_rows
from jvdata_bridge_mcp.tools._text import FlexibleHorseNumber, clean_whitespace, normalize_horse_number
from jvdata_bridge_mcp.tools.bloodline._lineage import analyze_runners_5gen_and_lineage
from jvdata_bridge_mcp.tools.bloodline._pedigree_data import (
    ancestor_by_relation,
    clean_breeding_id,
    unpack_pedigree,
)

RaceCode = Annotated[str, Field(description="対象レースを識別する16桁のレースコード")]
MaxGeneration = Annotated[int, Field(ge=3, le=5, description="展開する最大血統世代（3〜5、既定5）")]


class PedigreeItem(BaseModel):
    """指定馬番の世代別血統表の1件。"""

    model_config = ConfigDict(extra="forbid")

    race_code: str = Field(description="レースコード")
    horse_number: int | None = Field(default=None, description="馬番")
    horse_id: str = Field(description="競走馬ID")
    horse_name: str | None = Field(default=None, description="馬名")
    pedigree_position: int | None = Field(default=None, description="血統表上の位置（1〜62）")
    relation_code: str | None = Field(default=None, description="関係コード")
    relation_name: str | None = Field(default=None, description="関係名")
    generation: int | None = Field(default=None, description="世代（1〜5）")
    parent_side: str | None = Field(default=None, description="父系・母系")
    ancestor_breeding_id: str | None = Field(default=None, description="祖先繁殖登録番号")
    ancestor_name: str | None = Field(default=None, description="祖先名")


class PedigreeCrossItem(BaseModel):
    """最小共通祖先へ集約したインブリード（クロス）1件の詳細。"""

    model_config = ConfigDict(extra="forbid")

    ancestor_name: str = Field(description="共通祖先名")
    ancestor_breeding_id: str | None = Field(default=None, description="共通祖先の繁殖登録番号")
    formula: str = Field(description="世代構成（例: 3x4）")
    blood_share: float = Field(description="血量比率（0〜1。例: 3x4は0.1875=18.75%）")
    is_cross_side: bool = Field(description="父系と母系を跨ぐクロスか")


class BloodlineFetchPedigreeOutput(BaseModel):
    """指定馬番の世代別血統表、父系・母父系統、5代クロスと緊張・緩和構造。"""

    race_code: str = Field(default="", description="レースコード")
    horse_number: int | None = Field(default=None, description="馬番")
    horse_id: str | None = Field(default=None, description="競走馬ID")
    horse_name: str | None = Field(default=None, description="馬名")
    sire_name: str | None = Field(default=None, description="父馬名")
    sire_sub_system: str | None = Field(default=None, description="父の小系統（JRA-VAN系統分類）")
    sire_major_system: str | None = Field(default=None, description="父の大系統")
    dam_name: str | None = Field(default=None, description="母馬名")
    dam_sire_name: str | None = Field(default=None, description="母父名（ブルードメアサイアー）")
    dam_sire_sub_system: str | None = Field(default=None, description="母父の小系統")
    dam_sire_major_system: str | None = Field(default=None, description="母父の大系統")
    inbreeding_3gen: list[str] = Field(default_factory=list, description="3代以内のインブリード構成")
    inbreeding_5gen: list[str] = Field(default_factory=list, description="5代以内の最小共通祖先クロス構成")
    cross_details_5gen: list[PedigreeCrossItem] = Field(default_factory=list, description="5代クロスの血量・世代詳細")
    full_sibling_crosses: list[str] = Field(default_factory=list, description="全きょうだいクロス（該当する場合）")
    inbreeding_coefficient_5gen: float = Field(default=0.0, description="5代血統表に基づくWright近交係数")
    mating_structure: str = Field(
        default="outcross",
        description="配合構造（outcross=5代アウトブリード緩和 / linebreeding / close_inbreeding / distant_linebreeding）",
    )
    pedigrees: list[PedigreeItem] = Field(description="世代別血統表（最大5代・62スロット）")


_SQL = """
WITH target_cards AS MATERIALIZED (
    SELECT c.race_id, c.horse_number, c.horse_id, c.horse_name
    FROM jv_mart.race_cards AS c
    WHERE c.race_id = :race_code AND c.horse_number = :horse_number
    ORDER BY c.horse_id
    LIMIT :limit
), target_horses AS MATERIALIZED (
    SELECT h.horse_id, h.pedigree_three_generations
    FROM jv_data.horses AS h
    WHERE h.horse_id = ANY(ARRAY(SELECT horse_id FROM target_cards WHERE horse_id IS NOT NULL))
)
SELECT
    c.race_id AS race_code,
    c.horse_number,
    c.horse_id,
    c.horse_name,
    h.pedigree_three_generations
FROM target_cards AS c
LEFT JOIN target_horses AS h ON h.horse_id = c.horse_id
ORDER BY c.horse_id
"""


def build_bloodline_fetch_pedigree_tool(database: JvDataDatabase) -> Callable[..., object]:
    """共有read-only DBを注入したbloodline_fetch_pedigree関数を作る。"""

    async def bloodline_fetch_pedigree(
        horse_number: FlexibleHorseNumber,
        race_code: RaceCode,
        max_generation: MaxGeneration = 5,
    ) -> BloodlineFetchPedigreeOutput:
        """対象レースの指定馬番の最大5代血統表・系統・インブリード構造を取得する。

        馬番からhorse_idを解決し、父母・母父、JRA-VAN公式系統（大系統・小系統）、
        5代最小共通祖先クロスと血量、全きょうだいクロス、近交係数・配合構造（緊張と緩和）、
        および最大62祖先の世代別血統表を返す。

        Args:
            horse_number: 対象レースの馬番（1〜18、整数または文字列）。
            race_code: 対象レースのレースコード。
            max_generation: 返却する最大世代（3〜5、既定5）。

        Returns:
            指定馬の血統表および配合構造要約。
        """

        normalized_horse_number = normalize_horse_number(horse_number)
        capped_gen = max(3, min(int(max_generation), 5))
        rows = await fetch_rows(
            database,
            _SQL,
            {"horse_number": normalized_horse_number, "race_code": race_code, "limit": 1_000},
            disable_jit=True,
        )
        if not rows:
            return BloodlineFetchPedigreeOutput(
                race_code=race_code,
                horse_number=normalized_horse_number,
                pedigrees=[],
            )
        row = rows[0]
        horse_id = str(row.get("horse_id") or "")
        horse_name = clean_whitespace(row.get("horse_name"))
        num = int(row["horse_number"]) if row.get("horse_number") is not None else normalized_horse_number
        unpacked_3gen = unpack_pedigree(row.get("pedigree_three_generations"))
        key = horse_id or "target"
        expanded_map, summary_map, lineages = await analyze_runners_5gen_and_lineage(database, {key: unpacked_3gen})
        expanded = expanded_map[key]
        summary = summary_map[key]

        visible_slots = [
            slot
            for slot in expanded
            if isinstance(slot.get("generation"), int) and int(slot["generation"]) <= capped_gen
        ]
        items = [
            PedigreeItem(
                race_code=str(row.get("race_code") or race_code),
                horse_number=num,
                horse_id=horse_id,
                horse_name=horse_name,
                **slot,
            )
            for slot in visible_slots
        ]
        sire = ancestor_by_relation(unpacked_3gen, "sire")
        dam = ancestor_by_relation(unpacked_3gen, "dam")
        dam_sire = ancestor_by_relation(unpacked_3gen, "dam_sire")
        sire_id = clean_breeding_id(sire.get("ancestor_breeding_id")) if sire else None
        bms_id = clean_breeding_id(dam_sire.get("ancestor_breeding_id")) if dam_sire else None
        sire_lin = lineages.get(sire_id) if sire_id else None
        bms_lin = lineages.get(bms_id) if bms_id else None

        return BloodlineFetchPedigreeOutput(
            race_code=str(row.get("race_code") or race_code),
            horse_number=num,
            horse_id=horse_id or None,
            horse_name=horse_name,
            sire_name=str(sire["ancestor_name"]) if sire and sire.get("ancestor_name") else None,
            sire_sub_system=sire_lin.sub_system_name if sire_lin else None,
            sire_major_system=sire_lin.major_system_name if sire_lin else None,
            dam_name=str(dam["ancestor_name"]) if dam and dam.get("ancestor_name") else None,
            dam_sire_name=str(dam_sire["ancestor_name"]) if dam_sire and dam_sire.get("ancestor_name") else None,
            dam_sire_sub_system=bms_lin.sub_system_name if bms_lin else None,
            dam_sire_major_system=bms_lin.major_system_name if bms_lin else None,
            inbreeding_3gen=summary.inbreeding_3gen,
            inbreeding_5gen=summary.inbreeding_5gen,
            cross_details_5gen=[
                PedigreeCrossItem(
                    ancestor_name=c.ancestor_name,
                    ancestor_breeding_id=c.ancestor_breeding_id,
                    formula=c.formula,
                    blood_share=c.blood_share,
                    is_cross_side=c.is_cross_side,
                )
                for c in summary.cross_details_5gen
            ],
            full_sibling_crosses=summary.full_sibling_crosses,
            inbreeding_coefficient_5gen=summary.inbreeding_coefficient_5gen,
            mating_structure=summary.mating_structure,
            pedigrees=items,
        )

    return bloodline_fetch_pedigree
