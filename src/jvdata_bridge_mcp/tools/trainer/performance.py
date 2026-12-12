"""調教師の基本成績を直接SQLで集計するMCPツール。"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Callable

from pydantic import BaseModel, ConfigDict, Field

from jvdata_bridge_mcp.database import JvDataDatabase
from jvdata_bridge_mcp.tools._people import PeriodLiteral, person_history_sql, person_period
from jvdata_bridge_mcp.tools._race_boundary import RaceBoundary, RaceCode, period_dates, resolve_race_boundary
from jvdata_bridge_mcp.tools._runtime import fetch_rows
from jvdata_bridge_mcp.tools._text import clean_person_name, clean_whitespace

TrainerCode = Annotated[str, Field(description="調教師コード")]


class TrainerPerformanceItem(BaseModel):
    """調教師のプロフィールと成績集計1件。"""

    model_config = ConfigDict(extra="forbid")

    trainer_code: str = Field(description="調教師コード")
    trainer_name: str | None = Field(default=None, description="調教師名")
    is_active: bool | None = Field(default=None, description="現役か")
    affiliation_name: str | None = Field(default=None, description="所属")
    licensed_date: str | None = Field(default=None, description="免許日")
    provisional_starts: int = 0
    starts: int = Field(description="出走数")
    wins: int = Field(description="勝利数")
    top3_finishes: int = Field(description="3着以内数")
    win_rate: float | None = Field(default=None, description="勝率（0〜1）")
    top3_rate: float | None = Field(default=None, description="複勝率（0〜1）")
    flat_prize_money_yen: int | None = Field(default=None, description="平地賞金。円")
    note: str | None = Field(default=None, description="招待調教師や対象期間未出走に関する補足")


class AnalyzeTrainerPerformanceOutput(BaseModel):
    """調教師のプロフィールと成績集計。"""

    aggregation_scope: str = "people_statistics:single_period:flat_total"
    period: str = "career"
    boundary: RaceBoundary | None = None
    performances: list[TrainerPerformanceItem] = Field(description="調教師プロフィールと成績")


_SQL = """
SELECT
    t.trainer_id AS trainer_code,
    t.trainer_name,
    t.is_active,
    t.affiliation_name,
    t.licensed_date,
    COALESCE(SUM(s.finish_count), 0) AS starts,
    COALESCE(SUM(s.finish_count) FILTER (WHERE s.finish_index = 0), 0) AS wins,
    COALESCE(SUM(s.finish_count) FILTER (WHERE s.finish_index <= 2), 0) AS top3_finishes,
    MAX(s.flat_prize_money_yen) AS flat_prize_money_yen
FROM jv_mart.trainers AS t
LEFT JOIN jv_mart.people_statistics AS s ON s.person_type = 'trainer' AND s.person_id = t.trainer_id
    AND s.period_index = :period_index AND s.condition_code = 'flat_total'
WHERE t.trainer_id = :trainer_code
GROUP BY t.trainer_id, t.trainer_name, t.is_active, t.affiliation_name, t.licensed_date
"""

_CARD_NAME_SQL = """
SELECT DISTINCT trainer_name
FROM jv_mart.race_cards
WHERE trainer_id = :trainer_code
  AND trainer_name IS NOT NULL
ORDER BY trainer_name
LIMIT 1
"""


def build_analyze_trainer_performance_tool(database: JvDataDatabase) -> Callable[..., object]:
    """共有read-only DBを注入したanalyze_trainer_performance関数を作る。"""

    async def analyze_trainer_performance(
        trainer_code: TrainerCode,
        period: Annotated[PeriodLiteral, Field(description="career / current_year / previous_year")] = "career",
        race_code: RaceCode = "",
    ) -> AnalyzeTrainerPerformanceOutput:
        """調教師の基本成績を取得する。

        プロフィール、出走数、勝利数、複勝圏数、勝率・複勝率、賞金を返す。

        Args:
            trainer_code: 調教師コード。
            period: career / current_year / previous_year。
            race_code: 境界基準のレースコード。

        Returns:
            調教師成績。
        """

        code = trainer_code.strip()
        period_index = person_period(period)
        boundary = await resolve_race_boundary(database, race_code)
        if race_code:
            start, end = period_dates(date.fromisoformat(boundary.race_date), period)
            rows = await fetch_rows(
                database,
                "WITH stats AS ("
                + person_history_sql("trainer")
                + """
                ) SELECT s.*,t.is_active,t.affiliation_name,t.licensed_date
                FROM stats s LEFT JOIN jv_mart.trainers t ON t.trainer_id=s.trainer_code
                """,
                {
                    "person_id": code,
                    **boundary.parameters(),
                    "include_provisional": True,
                    "start_date": start,
                    "end_date": end,
                    "venue": "",
                    "surface": "flat",
                    "distance_min": 0,
                    "distance_max": 0,
                    "is_graded": False,
                },
                disable_jit=True,
            )
            allowed = set(TrainerPerformanceItem.model_fields)
            rows = [{k: v for k, v in row.items() if k in allowed} for row in rows if int(row.get("starts") or 0) > 0]
            scope = "complete_stored_JRA_flat_runs_before_target_and_now; provisional_can_be_revised"
        else:
            rows = await fetch_rows(database, _SQL, {"trainer_code": code, "period_index": period_index})
            scope = "people_statistics:single_period:flat_total"

        if not rows:
            fallback = await fetch_rows(database, _CARD_NAME_SQL, {"trainer_code": code})
            if fallback:
                rows = [
                    {
                        "trainer_code": code,
                        "trainer_name": fallback[0].get("trainer_name"),
                        "starts": 0,
                        "wins": 0,
                        "top3_finishes": 0,
                        "note": "JRA調教師マスター未登録または対象期間のJRA完了実績なし（地方・海外招待等）",
                    }
                ]

        enriched = []
        for row in rows:
            starts = int(row.get("starts") or 0)
            wins = int(row.get("wins") or 0)
            top3 = int(row.get("top3_finishes") or 0)
            enriched.append(
                {
                    **row,
                    "trainer_name": clean_person_name(row.get("trainer_name")),
                    "affiliation_name": clean_whitespace(row.get("affiliation_name")),
                    "win_rate": round(wins / starts, 4) if starts else None,
                    "top3_rate": round(top3 / starts, 4) if starts else None,
                }
            )
        return AnalyzeTrainerPerformanceOutput(
            performances=enriched, period=period, aggregation_scope=scope, boundary=boundary
        )

    return analyze_trainer_performance
