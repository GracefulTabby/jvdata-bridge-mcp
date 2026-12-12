"""競走馬の基本情報・系統・5代クロス要約を直接SQLで取得するMCPツール。"""

from __future__ import annotations

from typing import Annotated, Callable

from pydantic import BaseModel, ConfigDict, Field

from jvdata_bridge_mcp.database import JvDataDatabase
from jvdata_bridge_mcp.tools._runtime import fetch_rows
from jvdata_bridge_mcp.tools._text import clean_person_name, clean_whitespace
from jvdata_bridge_mcp.tools.bloodline._lineage import analyze_runners_5gen_and_lineage
from jvdata_bridge_mcp.tools.bloodline._pedigree_data import (
    ancestor_by_relation,
    clean_breeding_id,
    unpack_pedigree,
)

HorseName = Annotated[str, Field(description="競走馬名による検索条件")]
KettoTorokuBango = Annotated[str, Field(description="競走馬の血統登録番号")]


class HorseDetailsItem(BaseModel):
    """競走馬の基本情報1件。"""

    model_config = ConfigDict(extra="forbid")

    horse_id: str = Field(description="競走馬ID")
    horse_name: str | None = Field(default=None, description="馬名")
    horse_name_kana: str | None = Field(default=None, description="馬名かな")
    horse_name_english: str | None = Field(default=None, description="英字馬名")
    sex_code: str | None = Field(default=None, description="性別コード")
    sex_name: str | None = Field(default=None, description="性別")
    breed_code: str | None = Field(default=None, description="品種コード")
    breed_name: str | None = Field(default=None, description="品種名")
    coat_color_code: str | None = Field(default=None, description="毛色コード")
    coat_color_name: str | None = Field(default=None, description="毛色")
    sire_name: str | None = Field(default=None, description="父馬名")
    sire_sub_system: str | None = Field(default=None, description="父の小系統")
    sire_major_system: str | None = Field(default=None, description="父の大系統")
    dam_name: str | None = Field(default=None, description="母馬名")
    dam_sire_name: str | None = Field(default=None, description="母父名")
    dam_sire_sub_system: str | None = Field(default=None, description="母父の小系統")
    dam_sire_major_system: str | None = Field(default=None, description="母父の大系統")
    inbreeding_5gen: list[str] = Field(default_factory=list, description="5代以内の最小共通祖先クロス")
    mating_structure: str | None = Field(default=None, description="配合構造（緊張と緩和）")
    birth_date: str | None = Field(default=None, description="生年月日")
    registered_date: str | None = Field(default=None, description="登録日")
    deregistered_date: str | None = Field(default=None, description="抹消日")
    is_active: bool | None = Field(default=None, description="現役か")
    registration_status: str | None = Field(default=None, description="登録状態")
    trainer_id: str | None = Field(default=None, description="調教師ID")
    trainer_name: str | None = Field(default=None, description="調教師名")
    breeder_id: str | None = Field(default=None, description="生産者ID")
    breeder_name: str | None = Field(default=None, description="生産者名")
    owner_id: str | None = Field(default=None, description="馬主ID")
    owner_name: str | None = Field(default=None, description="馬主名")
    flat_prize_money_yen: int | None = Field(default=None, description="平地賞金。円")
    jump_prize_money_yen: int | None = Field(default=None, description="障害賞金。円")
    front_runner_count: int | None = Field(default=None, description="逃げ件数")
    stalker_count: int | None = Field(default=None, description="先行件数")
    closer_count: int | None = Field(default=None, description="差し件数")
    deep_closer_count: int | None = Field(default=None, description="追込件数")
    registered_race_count: int | None = Field(default=None, description="登録レース数")


class GetHorseDetailsOutput(BaseModel):
    """競走馬の基本情報。"""

    horses: list[HorseDetailsItem] = Field(description="競走馬詳細一覧")


_SQL = """
WITH matched_horses AS MATERIALIZED (
    SELECT
        h.horse_id,
        h.horse_name,
        h.horse_name_kana,
        h.horse_name_english,
        h.sex_code,
        h.sex_name,
        h.breed_code,
        h.breed_name,
        h.coat_color_code,
        h.coat_color_name,
        h.birth_date,
        h.registered_date,
        h.deregistered_date,
        h.is_active,
        h.registration_status,
        h.trainer_id,
        h.trainer_short_name AS trainer_name,
        h.breeder_id,
        h.breeder_name,
        h.owner_id,
        h.owner_name,
        h.flat_prize_money_yen,
        h.jump_prize_money_yen,
        h.front_runner_count,
        h.stalker_count,
        h.closer_count,
        h.deep_closer_count,
        h.registered_race_count
    FROM jv_mart.horses AS h
    WHERE (:horse_name = '' OR h.horse_name ILIKE '%' || :horse_name || '%')
      AND (:ketto_toroku_bango = '' OR h.horse_id = :ketto_toroku_bango)
    ORDER BY h.is_active DESC, h.horse_id
    LIMIT :limit
), pedigrees AS MATERIALIZED (
    SELECT dh.horse_id, dh.pedigree_three_generations
    FROM jv_data.horses AS dh
    WHERE dh.horse_id = ANY(ARRAY(SELECT horse_id FROM matched_horses))
)
SELECT
    m.*,
    p.pedigree_three_generations -> 0 ->> 'f018_b' AS sire_name,
    p.pedigree_three_generations -> 1 ->> 'f018_b' AS dam_name,
    p.pedigree_three_generations -> 4 ->> 'f018_b' AS dam_sire_name,
    p.pedigree_three_generations
FROM matched_horses AS m
LEFT JOIN pedigrees AS p ON p.horse_id = m.horse_id
ORDER BY m.is_active DESC, m.horse_id
"""


def build_get_horse_details_tool(database: JvDataDatabase) -> Callable[..., object]:
    """共有read-only DBを注入したget_horse_details関数を作る。"""

    async def get_horse_details(
        horse_name: HorseName = "",
        ketto_toroku_bango: KettoTorokuBango = "",
    ) -> GetHorseDetailsOutput:
        """競走馬の基本情報と血統系統・5代クロス構成を取得する。

        競走馬名または血統登録番号で検索し、プロフィール・父母母父・JRA-VAN系統（大系統・小系統）・
        5代インブリード・所属・賞金・脚質集計を返す。

        Args:
            horse_name: 競走馬名の部分一致条件。
            ketto_toroku_bango: 血統登録番号。データモデル上のhorse_idも照合する。

        Returns:
            競走馬の基本情報。
        """

        normalized_horse_name = horse_name.strip()
        normalized_ketto_toroku_bango = ketto_toroku_bango.strip()
        if not normalized_horse_name and not normalized_ketto_toroku_bango:
            raise ValueError("horse_name or ketto_toroku_bango is required")
        rows = await fetch_rows(
            database,
            _SQL,
            {
                "horse_name": normalized_horse_name,
                "ketto_toroku_bango": normalized_ketto_toroku_bango,
                "limit": 100,
            },
            disable_jit=True,
        )
        unpacked_by_hid = {
            str(r["horse_id"]): unpack_pedigree(r.get("pedigree_three_generations"))
            for r in rows
            if r.get("horse_id")
        }
        _, summary_by_hid, lineages = (
            await analyze_runners_5gen_and_lineage(database, unpacked_by_hid)
            if unpacked_by_hid
            else ({}, {}, {})
        )

        cleaned = []
        for row in rows:
            raw = dict(row)
            raw_ped = raw.pop("pedigree_three_generations", None)
            hid = str(raw.get("horse_id") or "")
            unpacked = unpacked_by_hid.get(hid) or unpack_pedigree(raw_ped)
            sire = ancestor_by_relation(unpacked, "sire")
            bms = ancestor_by_relation(unpacked, "dam_sire")
            sid = clean_breeding_id(sire.get("ancestor_breeding_id")) if sire else None
            bid = clean_breeding_id(bms.get("ancestor_breeding_id")) if bms else None
            sire_lin = lineages.get(sid) if sid else None
            bms_lin = lineages.get(bid) if bid else None
            ped_summary = summary_by_hid.get(hid)
            cleaned.append(
                {
                    **raw,
                    "horse_name": clean_whitespace(raw.get("horse_name")),
                    "sire_name": clean_whitespace(raw.get("sire_name")),
                    "sire_sub_system": sire_lin.sub_system_name if sire_lin else None,
                    "sire_major_system": sire_lin.major_system_name if sire_lin else None,
                    "dam_name": clean_whitespace(raw.get("dam_name")),
                    "dam_sire_name": clean_whitespace(raw.get("dam_sire_name")),
                    "dam_sire_sub_system": bms_lin.sub_system_name if bms_lin else None,
                    "dam_sire_major_system": bms_lin.major_system_name if bms_lin else None,
                    "inbreeding_5gen": ped_summary.inbreeding_5gen if ped_summary else [],
                    "mating_structure": ped_summary.mating_structure if ped_summary else None,
                    "trainer_name": clean_person_name(raw.get("trainer_name")),
                    "breeder_name": clean_whitespace(raw.get("breeder_name")),
                    "owner_name": clean_whitespace(raw.get("owner_name")),
                }
            )
        return GetHorseDetailsOutput(horses=cleaned)

    return get_horse_details
