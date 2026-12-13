"""対象レースの保存済み出馬表から、予想に使う基本項目だけを返す。"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Callable

from pydantic import BaseModel, ConfigDict, Field

from jvdata_bridge_mcp.database import JvDataDatabase
from jvdata_bridge_mcp.tools._race_date import race_date_from_code
from jvdata_bridge_mcp.tools._runtime import fetch_rows
from jvdata_bridge_mcp.tools._text import clean_person_name, clean_whitespace

RaceCode = Annotated[str, Field(description="対象レースを識別する16桁のレースコード")]

_APPRENTICE_REDUCTION_KG = {"1": 1.0, "2": 2.0, "3": 3.0, "4": 4.0}
_APPRENTICE_MARK = {"1": "☆", "2": "△", "3": "▲", "4": "★", "9": "◇"}


class EntryItem(BaseModel):
    """市場と結果を含まない現在収録の基本出馬表。"""

    model_config = ConfigDict(extra="forbid")
    race_code: str
    horse_number: int
    horse_id: str
    horse_name: str
    frame_number: int | None = None
    sex_name: str | None = None
    horse_age: int | None = None
    birth_date: str | None = Field(default=None, description="生年月日（ISO日付）")
    breeder_name: str | None = Field(default=None, description="生産者名")
    auction_price_yen: int | None = Field(default=None, description="対象レース日以前のセリ最高取引価格（円）")
    affiliation_name: str | None = None
    jockey_id: str | None = None
    jockey_name: str | None = None
    apprentice_code: str | None = None
    apprentice_weight_reduction_kg: float | None = None
    trainer_id: str | None = None
    trainer_name: str | None = None
    owner_name: str | None = None
    assigned_weight_kg: float | None = None


class EntriesListOutput(BaseModel):
    """保存済みの基本項目を復元した馬番順の出馬表。"""

    entries: list[EntryItem] = Field(description="馬番順の復元出馬表")
    race_date: str
    market_fields_included: bool = False
    target_results_included: bool = False
    reconstruction_status: str = "current_stored_entry_fields; no_historical_replay"


_SQL = """
SELECT DISTINCT ON (c.race_id, c.horse_number)
    c.race_id AS race_code, c.horse_number, c.horse_id, c.horse_name, c.frame_number, c.sex_name, c.horse_age,
    h.birth_date, h.breeder_name, mp.auction_price_yen,
    c.affiliation_name, c.jockey_id, c.jockey_name, c.apprentice_code,
    c.trainer_id, c.trainer_name, c.owner_name, c.assigned_weight_kg
FROM jv_mart.race_cards AS c
LEFT JOIN jv_mart.horses AS h ON h.horse_id = c.horse_id
LEFT JOIN LATERAL (
    SELECT MAX(m.transaction_price_yen) AS auction_price_yen
    FROM jv_mart.horse_market_prices AS m
    WHERE m.horse_id = c.horse_id
      AND COALESCE(m.data_stage_code, '') <> '0'
      AND m.transaction_price_yen > 0
      AND COALESCE(m.market_end_date, m.market_start_date, m.created_date) < :target_date
) AS mp ON TRUE
WHERE c.race_id = :race_code AND c.horse_number BETWEEN 1 AND 18
ORDER BY c.race_id, c.horse_number, c.horse_id
"""


def build_entries_list_tool(database: JvDataDatabase) -> Callable[..., object]:
    """read-only DBを注入したentries_list関数を作る。"""

    async def entries_list(race_code: RaceCode) -> EntriesListOutput:
        """保存済み出馬表の馬、枠、生年月日、生産者、セリ価格、所属、騎手、見習減量、調教師、馬主、斤量を取得する。

        馬体重、結果側の取消・除外状態、対象レースのオッズ・人気・結果は含めない。
        現在のAV/JC通知はrace_forecast_context.current_entry_observationsで別に確認する。
        現在収録の基本項目を返す。過去時点の出馬表の再現は行わない。
        """

        target_date = race_date_from_code(race_code)
        rows = await fetch_rows(database, _SQL, {"race_code": race_code, "target_date": target_date})
        for row in rows:
            code = str(row.get("apprentice_code") or "").strip()
            row["apprentice_code"] = code if code and code != "0" else None
            row["apprentice_weight_reduction_kg"] = _APPRENTICE_REDUCTION_KG.get(code)
            raw_birth = row.get("birth_date")
            row["birth_date"] = raw_birth.isoformat() if isinstance(raw_birth, date) else clean_whitespace(raw_birth)
            row["breeder_name"] = clean_whitespace(row.get("breeder_name"))
            raw_price = row.get("auction_price_yen")
            row["auction_price_yen"] = (
                int(raw_price) if isinstance(raw_price, (int, float)) and not isinstance(raw_price, bool) else None
            )
            row["jockey_name"] = clean_person_name(row.get("jockey_name"))
            row["trainer_name"] = clean_person_name(row.get("trainer_name"))
            row["owner_name"] = clean_whitespace(row.get("owner_name"))
            row["affiliation_name"] = clean_whitespace(row.get("affiliation_name"))
        return EntriesListOutput(entries=rows, race_date=target_date.isoformat())

    return entries_list
