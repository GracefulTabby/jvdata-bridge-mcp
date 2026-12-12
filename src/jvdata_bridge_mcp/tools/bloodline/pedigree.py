"""出走馬の3代血統表・父母母父・インブリードを高速取得するMCPツール。"""

from __future__ import annotations

from typing import Annotated, Callable

from pydantic import BaseModel, ConfigDict, Field

from jvdata_bridge_mcp.database import JvDataDatabase
from jvdata_bridge_mcp.tools._runtime import fetch_rows
from jvdata_bridge_mcp.tools._text import FlexibleHorseNumber, clean_whitespace, normalize_horse_number
from jvdata_bridge_mcp.tools.bloodline._pedigree_data import (
    ancestor_by_relation,
    detect_inbreeding_3gen,
    unpack_pedigree,
)

RaceCode = Annotated[str, Field(description="対象レースを識別する16桁のレースコード")]


class PedigreeItem(BaseModel):
    """指定馬番の世代別血統表の1件。"""

    model_config = ConfigDict(extra="forbid")

    race_code: str = Field(description="レースコード")
    horse_number: int | None = Field(default=None, description="馬番")
    horse_id: str = Field(description="競走馬ID")
    horse_name: str | None = Field(default=None, description="馬名")
    pedigree_position: int | None = Field(default=None, description="血統表上の位置")
    relation_code: str | None = Field(default=None, description="関係コード")
    relation_name: str | None = Field(default=None, description="関係名")
    generation: int | None = Field(default=None, description="世代")
    parent_side: str | None = Field(default=None, description="父系・母系")
    ancestor_breeding_id: str | None = Field(default=None, description="祖先繁殖登録番号")
    ancestor_name: str | None = Field(default=None, description="祖先名")


class BloodlineFetchPedigreeOutput(BaseModel):
    """指定馬番の世代別血統表と主要血統要約。"""

    race_code: str = Field(default="", description="レースコード")
    horse_number: int | None = Field(default=None, description="馬番")
    horse_id: str | None = Field(default=None, description="競走馬ID")
    horse_name: str | None = Field(default=None, description="馬名")
    sire_name: str | None = Field(default=None, description="父馬名")
    dam_name: str | None = Field(default=None, description="母馬名")
    dam_sire_name: str | None = Field(default=None, description="母父名（ブルードメアサイアー）")
    inbreeding_3gen: list[str] = Field(default_factory=list, description="3代以内のインブリード構成")
    pedigrees: list[PedigreeItem] = Field(description="世代別血統表")


_SQL = """
SELECT
    c.race_id AS race_code,
    c.horse_number,
    c.horse_id,
    c.horse_name,
    h.pedigree_three_generations
FROM jv_mart.race_cards AS c
LEFT JOIN jv_data.horses AS h ON h.horse_id = c.horse_id
WHERE c.race_id = :race_code AND c.horse_number = :horse_number
ORDER BY c.horse_id
LIMIT :limit
"""


def build_bloodline_fetch_pedigree_tool(database: JvDataDatabase) -> Callable[..., object]:
    """共有read-only DBを注入したbloodline_fetch_pedigree関数を作る。"""

    async def bloodline_fetch_pedigree(
        horse_number: FlexibleHorseNumber,
        race_code: RaceCode,
    ) -> BloodlineFetchPedigreeOutput:
        """対象レースの指定馬番の3代血統表を取得する。

        馬番からhorse_idを解決し、父母・母父・3代インブリードと14祖先の世代別血統表を返す。

        Args:
            horse_number: 対象レースの馬番（1〜18、整数または文字列）。
            race_code: 対象レースのレースコード。

        Returns:
            指定馬の血統表。
        """

        normalized_horse_number = normalize_horse_number(horse_number)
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
        unpacked = unpack_pedigree(row.get("pedigree_three_generations"))
        items = [
            PedigreeItem(
                race_code=str(row.get("race_code") or race_code),
                horse_number=num,
                horse_id=horse_id,
                horse_name=horse_name,
                **slot,
            )
            for slot in unpacked
        ]
        sire = ancestor_by_relation(unpacked, "sire")
        dam = ancestor_by_relation(unpacked, "dam")
        dam_sire = ancestor_by_relation(unpacked, "dam_sire")
        return BloodlineFetchPedigreeOutput(
            race_code=str(row.get("race_code") or race_code),
            horse_number=num,
            horse_id=horse_id or None,
            horse_name=horse_name,
            sire_name=str(sire["ancestor_name"]) if sire and sire.get("ancestor_name") else None,
            dam_name=str(dam["ancestor_name"]) if dam and dam.get("ancestor_name") else None,
            dam_sire_name=str(dam_sire["ancestor_name"]) if dam_sire and dam_sire.get("ancestor_name") else None,
            inbreeding_3gen=detect_inbreeding_3gen(unpacked),
            pedigrees=items,
        )

    return bloodline_fetch_pedigree
