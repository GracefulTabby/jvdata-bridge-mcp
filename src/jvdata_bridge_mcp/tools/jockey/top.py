"""騎手ランキングを直接SQLで取得するMCPツール。"""

from __future__ import annotations

from typing import Annotated, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field

from jvdata_bridge_mcp.database import JvDataDatabase
from jvdata_bridge_mcp.tools._people import PeriodLiteral, person_period
from jvdata_bridge_mcp.tools._runtime import fetch_rows
from jvdata_bridge_mcp.tools._text import clean_person_name

Limit = Annotated[int, Field(description="返却する最大件数")]
SortBy = Annotated[Literal["win_rate", "top3_rate", "wins", "prize"], Field(description="並び順の基準")]
MinStarts = Annotated[int, Field(description="ランキング対象にする最小出走数")]


class TopJockeyItem(BaseModel):
    """成績上位の騎手ランキング1件。"""

    model_config = ConfigDict(extra="forbid")

    jockey_code: str = Field(description="騎手コード")
    jockey_name: str | None = Field(default=None, description="騎手名")
    starts: int = Field(description="出走数")
    wins: int = Field(description="勝利数")
    top3_finishes: int = Field(description="3着以内数")
    win_rate: float | None = Field(default=None, description="勝率（0〜1）")
    top3_rate: float | None = Field(default=None, description="複勝率（0〜1）")
    flat_prize_money_yen: int | None = Field(default=None, description="平地賞金。円")


class GetTopJockeysOutput(BaseModel):
    """成績上位の騎手ランキング。"""

    period: str = Field(default="career", description="集計期間（career/current_year/previous_year）")
    active_only: bool = Field(default=True, description="現役騎手のみか")
    rankings: list[TopJockeyItem] = Field(description="成績上位の騎手")


_SQL = """
WITH overall AS (
    SELECT
        s.person_id AS jockey_code,
        MAX(s.person_name) AS jockey_name,
        SUM(s.finish_count) AS starts,
        SUM(s.finish_count) FILTER (WHERE s.finish_index = 0) AS wins,
        SUM(s.finish_count) FILTER (WHERE s.finish_index <= 2) AS top3_finishes,
        MAX(s.flat_prize_money_yen) AS flat_prize_money_yen
    FROM jv_mart.people_statistics AS s
    WHERE s.person_type = 'jockey'
      AND s.period_index = :period_index
      AND s.condition_code = 'flat_total'
    GROUP BY s.person_id
), ranked AS (
    SELECT
        o.jockey_code,
        COALESCE(j.jockey_name, o.jockey_name) AS jockey_name,
        o.starts,
        o.wins,
        o.top3_finishes,
        ROUND(o.wins::numeric / NULLIF(o.starts, 0), 4) AS win_rate,
        ROUND(o.top3_finishes::numeric / NULLIF(o.starts, 0), 4) AS top3_rate,
        o.flat_prize_money_yen
    FROM overall AS o
    LEFT JOIN jv_mart.jockeys AS j ON j.jockey_id = o.jockey_code
    WHERE o.starts >= :min_starts
      AND (:active_only = FALSE OR COALESCE(j.is_active, TRUE) IS TRUE)
)
SELECT
    jockey_code,
    jockey_name,
    starts,
    wins,
    top3_finishes,
    win_rate,
    top3_rate,
    flat_prize_money_yen
FROM ranked
ORDER BY
    CASE WHEN :sort_by = 'prize' THEN flat_prize_money_yen END DESC NULLS LAST,
    CASE WHEN :sort_by = 'wins' THEN wins END DESC NULLS LAST,
    CASE WHEN :sort_by = 'top3_rate' THEN top3_rate END DESC NULLS LAST,
    CASE WHEN :sort_by NOT IN ('prize', 'wins', 'top3_rate') THEN win_rate END DESC NULLS LAST,
    wins DESC, starts DESC, jockey_code
LIMIT :limit
"""


def build_get_top_jockeys_tool(database: JvDataDatabase) -> Callable[..., object]:
    """共有read-only DBを注入したget_top_jockeys関数を作る。"""

    async def get_top_jockeys(
        limit: Limit = 20,
        sort_by: SortBy = "win_rate",
        min_starts: MinStarts = 30,
        period: Annotated[PeriodLiteral, Field(description="career/current_year/previous_year")] = "career",
        active_only: Annotated[bool, Field(description="現役騎手のみに絞るか")] = True,
    ) -> GetTopJockeysOutput:
        """騎手の成績上位ランキングを取得する。

        平地総合の成績を対象に、期間・現役絞込み・並び基準（win_rate/top3_rate/wins/prize）に応じて、
        出走数、勝利数、複勝圏数、勝率・複勝率、賞金を返す。勝率順は少数出走の偶然を避けるため、
        ``min_starts``未満の騎手をランキングから除外する。

        Args:
            limit: 返却する最大件数。
            sort_by: win_rate / top3_rate / wins / prize。
            min_starts: ランキング対象にする最小出走数。既定値は30。
            period: career / current_year / previous_year。
            active_only: 現役騎手のみを対象にするか。

        Returns:
            騎手ランキング。
        """

        period_index = person_period(period)
        rows = await fetch_rows(
            database,
            _SQL,
            {
                "limit": max(1, min(limit, 1_000)),
                "sort_by": sort_by,
                "min_starts": max(0, min(min_starts, 1_000_000)),
                "period_index": period_index,
                "active_only": active_only,
            },
        )
        cleaned = [{**row, "jockey_name": clean_person_name(row.get("jockey_name"))} for row in rows]
        return GetTopJockeysOutput(period=period, active_only=active_only, rankings=cleaned)

    return get_top_jockeys
