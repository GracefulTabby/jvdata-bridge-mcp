"""複数競走馬の比較を直接SQLで実行するMCPツール。"""

from __future__ import annotations

import re
from typing import Annotated, Callable

from pydantic import BaseModel, ConfigDict, Field

from jvdata_bridge_mcp.database import JvDataDatabase
from jvdata_bridge_mcp.tools._race_boundary import RaceBoundary, RaceCode, before_boundary_sql, resolve_race_boundary
from jvdata_bridge_mcp.tools._runtime import fetch_rows
from jvdata_bridge_mcp.tools._text import clean_person_name, clean_whitespace

HorseToken = Annotated[
    str | list[str],
    Field(description="比較する競走馬名または馬ID（カンマ・読点・空白区切りの文字列または文字列リスト）"),
]


class HorseComparisonItem(BaseModel):
    """比較対象競走馬のプロフィール・血統・賞金・境界前戦績。"""

    model_config = ConfigDict(extra="forbid")

    horse_id: str = Field(description="競走馬ID")
    horse_name: str | None = Field(default=None, description="馬名")
    sex_name: str | None = Field(default=None, description="性別")
    birth_date: str | None = Field(default=None, description="生年月日")
    is_active: bool | None = Field(default=None, description="現役か")
    sire_name: str | None = Field(default=None, description="父馬名")
    dam_sire_name: str | None = Field(default=None, description="母父名")
    trainer_name: str | None = Field(default=None, description="調教師名")
    flat_prize_money_yen: int | None = Field(default=None, description="平地賞金。円")
    registered_race_count: int | None = Field(default=None, description="登録レース数")
    front_runner_count: int | None = Field(default=None, description="逃げ件数")
    stalker_count: int | None = Field(default=None, description="先行件数")
    closer_count: int | None = Field(default=None, description="差し件数")
    deep_closer_count: int | None = Field(default=None, description="追込件数")
    starts: int | None = Field(default=None, description="race_code指定時の対象レース前完了出走数")
    wins: int | None = Field(default=None, description="race_code指定時の対象レース前勝利数")
    top3_finishes: int | None = Field(default=None, description="race_code指定時の対象レース前3着以内数")
    win_rate: float | None = Field(default=None, description="race_code指定時の勝率（0〜1）")
    top3_rate: float | None = Field(default=None, description="race_code指定時の複勝率（0〜1）")


class CompareHorsesOutput(BaseModel):
    """比較対象競走馬のプロフィールと戦績。"""

    boundary: RaceBoundary | None = None
    horses: list[HorseComparisonItem] = Field(description="比較対象の競走馬一覧")


_SQL = """
WITH requested AS (
    SELECT ordinality AS request_order, trim(value) AS token
    FROM regexp_split_to_table(:horse_names, '[,、[:space:]]+') WITH ORDINALITY AS parts(value, ordinality)
    WHERE trim(value) <> ''
)
SELECT
    h.horse_id,
    h.horse_name,
    h.sex_name,
    h.birth_date,
    h.is_active,
    dh.pedigree_three_generations -> 0 ->> 'f018_b' AS sire_name,
    dh.pedigree_three_generations -> 4 ->> 'f018_b' AS dam_sire_name,
    h.trainer_short_name AS trainer_name,
    h.flat_prize_money_yen,
    h.registered_race_count,
    h.front_runner_count,
    h.stalker_count,
    h.closer_count,
    h.deep_closer_count
FROM requested AS q
JOIN jv_mart.horses AS h
  ON h.horse_id = q.token
  OR (
      h.horse_name = q.token
      AND NOT EXISTS (
          SELECT 1
          FROM jv_mart.horses AS id_match
          WHERE id_match.horse_id = q.token
      )
  )
LEFT JOIN jv_data.horses AS dh ON dh.horse_id = h.horse_id
ORDER BY q.request_order, h.horse_id
LIMIT :limit
"""

_STATS_SQL = f"""
SELECT
    h.horse_id,
    COUNT(*) AS starts,
    COUNT(*) FILTER (WHERE h.finish_position = 1) AS wins,
    COUNT(*) FILTER (WHERE h.finish_position <= 3) AS top3_finishes
FROM jv_mart.horse_runs AS h
WHERE h.horse_id = ANY(:horse_ids)
  AND (h.is_final_result IS TRUE OR h.result_status_code = 'provisional_complete')
  AND h.is_complete_result IS TRUE
  AND h.is_starter IS TRUE
  AND {before_boundary_sql("h")}
GROUP BY h.horse_id
"""


def build_compare_horses_tool(database: JvDataDatabase) -> Callable[..., object]:
    """共有read-only DBを注入したcompare_horses関数を作る。"""

    async def compare_horses(
        horse_names: HorseToken,
        race_code: RaceCode = "",
    ) -> CompareHorsesOutput:
        """複数の競走馬を比較する。

        馬名または馬IDをカンマ、読点、空白で区切り（またはリストで指定）、プロフィール・
        父母母父・賞金・出走数・脚質集計を比較する。各tokenは、馬IDとして完全一致する場合はIDを優先し、
        それ以外は馬名の完全一致で検索する。同名馬を区別する場合は馬IDを指定する。
        race_code指定時は対象レースより前のJRA完了成績と勝率・複勝率も添える。

        Args:
            horse_names: 比較する競走馬名または馬ID。
            race_code: 対象レースコード（境界付き戦績集計用、省略可）。

        Returns:
            指定された競走馬の比較行。
        """

        raw_input = " ".join(str(v) for v in horse_names) if isinstance(horse_names, list) else str(horse_names)
        normalized_horse_names = raw_input.strip()
        if not any(token for token in re.split(r"[,、\s]+", normalized_horse_names) if token):
            raise ValueError("horse_names must contain at least one horse ID or exact name")
        rows = await fetch_rows(database, _SQL, {"horse_names": normalized_horse_names, "limit": 100})

        boundary: RaceBoundary | None = None
        stats_by_id: dict[str, dict[str, object]] = {}
        if race_code:
            boundary = await resolve_race_boundary(database, race_code)
            horse_ids = [str(r["horse_id"]) for r in rows if r.get("horse_id")]
            if horse_ids:
                stat_rows = await fetch_rows(
                    database,
                    _STATS_SQL,
                    {"horse_ids": horse_ids, **boundary.parameters()},
                    disable_jit=True,
                )
                stats_by_id = {str(s["horse_id"]): dict(s) for s in stat_rows}

        enriched: list[dict[str, object]] = []
        for row in rows:
            item = dict(row)
            item["horse_name"] = clean_whitespace(item.get("horse_name"))
            item["sire_name"] = clean_whitespace(item.get("sire_name"))
            item["dam_sire_name"] = clean_whitespace(item.get("dam_sire_name"))
            item["trainer_name"] = clean_person_name(item.get("trainer_name"))
            stat = stats_by_id.get(str(row.get("horse_id") or ""))
            if stat is not None:
                starts = int(stat.get("starts") or 0)
                wins = int(stat.get("wins") or 0)
                top3 = int(stat.get("top3_finishes") or 0)
                item["starts"] = starts
                item["wins"] = wins
                item["top3_finishes"] = top3
                item["win_rate"] = round(wins / starts, 4) if starts else None
                item["top3_rate"] = round(top3 / starts, 4) if starts else None
            enriched.append(item)
        return CompareHorsesOutput(horses=enriched, boundary=boundary)

    return compare_horses
