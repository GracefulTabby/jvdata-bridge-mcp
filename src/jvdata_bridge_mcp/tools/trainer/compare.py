"""対象レースの調教師比較を一括集計するMCPツール。"""

from __future__ import annotations

from typing import Annotated, Callable

from pydantic import BaseModel, ConfigDict, Field

from jvdata_bridge_mcp.database import JvDataDatabase
from jvdata_bridge_mcp.tools._race_boundary import before_target_race_sql
from jvdata_bridge_mcp.tools._runtime import fetch_rows
from jvdata_bridge_mcp.tools._text import clean_person_name, clean_whitespace

RaceCode = Annotated[str, Field(description="対象レースを識別する16桁のレースコード")]


class TrainerComparisonItem(BaseModel):
    """対象レース出走馬の調教師比較1件。"""

    model_config = ConfigDict(extra="forbid")

    trainer_code: str = Field(description="調教師コード")
    trainer_name: str | None = Field(default=None, description="調教師名")
    affiliation_name: str | None = Field(default=None, description="所属（美浦/栗東/招待等）")
    horse_numbers: list[int] = Field(default_factory=list, description="管理出走馬の馬番一覧")
    starts: int = Field(description="過去5年のJRA出走数")
    wins: int = Field(description="過去5年の勝利数")
    top3_finishes: int = Field(description="過去5年の3着以内数")
    win_rate: float | None = Field(default=None, description="勝率（0〜1）")
    top3_rate: float | None = Field(default=None, description="複勝率（0〜1）")
    recent_1y_starts: int = Field(default=0, description="直近1年の出走数")
    recent_1y_top3_rate: float | None = Field(default=None, description="直近1年の複勝率（0〜1）")
    earned_prize_money_yen: int | None = Field(default=None, description="獲得賞金。円")


class CompareRaceTrainersOutput(BaseModel):
    """対象レース出走馬の調教師比較。"""

    result_policy: str = "complete_official_or_provisional; provisional_can_be_revised"

    trainers: list[TrainerComparisonItem] = Field(description="調教師比較")


_SQL = f"""
WITH target_cards AS MATERIALIZED (
    SELECT DISTINCT ON (horse_number)
        trainer_id,
        trainer_name,
        horse_number,
        race_date
    FROM jv_mart.race_cards
    WHERE race_id = :race_code
      AND trainer_id IS NOT NULL
      AND horse_number IS NOT NULL
    ORDER BY horse_number
), target AS MATERIALIZED (
    SELECT
        trainer_id,
        MAX(trainer_name) AS trainer_name,
        MAX(race_date) AS race_date,
        ARRAY_AGG(horse_number ORDER BY horse_number) AS horse_numbers
    FROM target_cards
    GROUP BY trainer_id
), matched_cards AS MATERIALIZED (
    SELECT
        e.trainer_id,
        e.race_id,
        e.race_date,
        e.horse_number,
        e.horse_id,
        t.race_date AS target_race_date
    FROM target AS t
    JOIN jv_mart.race_cards AS e
      ON e.trainer_id = t.trainer_id
     AND e.race_date >= t.race_date - INTERVAL '1825 days'
     AND {before_target_race_sql("e", "t.race_date")}
), agg AS MATERIALIZED (
    SELECT
        e.trainer_id,
        COUNT(*) AS starts,
        COUNT(*) FILTER (WHERE rr.finish_position = 1) AS wins,
        COUNT(*) FILTER (WHERE rr.finish_position <= 3) AS top3_finishes,
        COUNT(*) FILTER (WHERE e.race_date >= e.target_race_date - INTERVAL '365 days') AS recent_1y_starts,
        COUNT(*) FILTER (WHERE e.race_date >= e.target_race_date - INTERVAL '365 days' AND rr.finish_position <= 3)
            AS recent_1y_top3,
        SUM(rr.prize_money_yen) AS earned_prize_money_yen
    FROM matched_cards AS e
    JOIN jv_mart.race_results AS rr
      ON rr.race_id = e.race_id
     AND rr.horse_number = e.horse_number
     AND rr.horse_id = e.horse_id
    WHERE rr.race_id = ANY(ARRAY(SELECT DISTINCT race_id FROM matched_cards))
      AND (rr.is_final_result IS TRUE OR rr.result_status_code = 'provisional_complete')
      AND rr.is_complete_result IS TRUE
      AND rr.is_starter IS TRUE
    GROUP BY e.trainer_id
)
SELECT
    t.trainer_id AS trainer_code,
    COALESCE(tr.trainer_name, t.trainer_name) AS trainer_name,
    tr.affiliation_name,
    t.horse_numbers,
    COALESCE(a.starts, 0) AS starts,
    COALESCE(a.wins, 0) AS wins,
    COALESCE(a.top3_finishes, 0) AS top3_finishes,
    COALESCE(a.recent_1y_starts, 0) AS recent_1y_starts,
    COALESCE(a.recent_1y_top3, 0) AS recent_1y_top3,
    a.earned_prize_money_yen
FROM target AS t
LEFT JOIN agg AS a ON a.trainer_id = t.trainer_id
LEFT JOIN jv_mart.trainers AS tr ON tr.trainer_id = t.trainer_id
ORDER BY COALESCE(a.wins, 0) DESC, COALESCE(a.top3_finishes, 0) DESC, COALESCE(a.starts, 0) DESC, t.trainer_id
LIMIT :limit
"""


def build_compare_race_trainers_tool(database: JvDataDatabase) -> Callable[..., object]:
    """共有read-only DBを注入したcompare_race_trainers関数を作る。"""

    async def compare_race_trainers(race_code: RaceCode) -> CompareRaceTrainersOutput:
        """対象レースに出走する調教師を一括比較する。

        管理出走馬の馬番、所属、過去5年・直近1年の出走数、勝利数、複勝圏数、勝率・複勝率、
        獲得賞金を返す。地方・海外招待調教師も管理馬付きで保持する。

        Args:
            race_code: 対象レースのレースコード。

        Returns:
            調教師比較。
        """

        rows = await fetch_rows(database, _SQL, {"race_code": race_code, "limit": 100}, disable_jit=True)
        items: list[TrainerComparisonItem] = []
        for row in rows:
            starts = int(row.get("starts") or 0)
            wins = int(row.get("wins") or 0)
            top3 = int(row.get("top3_finishes") or 0)
            r1_starts = int(row.get("recent_1y_starts") or 0)
            r1_top3 = int(row.get("recent_1y_top3") or 0)
            items.append(
                TrainerComparisonItem(
                    trainer_code=str(row["trainer_code"]),
                    trainer_name=clean_person_name(row.get("trainer_name")),
                    affiliation_name=clean_whitespace(row.get("affiliation_name")),
                    horse_numbers=[int(n) for n in (row.get("horse_numbers") or []) if n is not None],
                    starts=starts,
                    wins=wins,
                    top3_finishes=top3,
                    win_rate=round(wins / starts, 4) if starts else None,
                    top3_rate=round(top3 / starts, 4) if starts else None,
                    recent_1y_starts=r1_starts,
                    recent_1y_top3_rate=round(r1_top3 / r1_starts, 4) if r1_starts else None,
                    earned_prize_money_yen=(
                        int(row["earned_prize_money_yen"]) if row.get("earned_prize_money_yen") is not None else None
                    ),
                )
            )
        return CompareRaceTrainersOutput(trainers=items)

    return compare_race_trainers
