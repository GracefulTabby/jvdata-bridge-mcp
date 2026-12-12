"""重賞レース検索を直接SQLで実行するMCPツール。"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Annotated, Callable

from pydantic import BaseModel, ConfigDict, Field

from jvdata_bridge_mcp.database import JvDataDatabase
from jvdata_bridge_mcp.tools._observation_scope import now_jst
from jvdata_bridge_mcp.tools._runtime import fetch_rows
from jvdata_bridge_mcp.tools._text import clean_whitespace
from jvdata_bridge_mcp.tools.race._class_facts import class_join_sql

Grade = Annotated[str, Field(description="G1、G2、G3、L、JG1〜JG3、またはall")]
Limit = Annotated[int, Field(description="返却する最大件数（1〜500）")]
RacecourseName = Annotated[str, Field(description="競馬場名または2桁コード（例: 中山, 09）")]
Year = Annotated[int, Field(description="開催年。0の場合は年で絞り込まない")]


class GradedRaceItem(BaseModel):
    """重賞レースの1件。"""

    model_config = ConfigDict(extra="forbid")

    race_code: str = Field(description="レースコード")
    race_date: str | None = Field(default=None, description="開催日")
    racecourse_code: str | None = Field(default=None, description="競馬場コード")
    racecourse_name: str | None = Field(default=None, description="競馬場名")
    race_number: int | None = Field(default=None, description="レース番号")
    scheduled_start_at: str | None = None
    declared_entry_count: int | None = None
    timezone: str = "Asia/Tokyo"
    race_name: str | None = Field(default=None, description="レース名")
    age_condition_name: str | None = Field(default=None, description="年齢・種別条件名")
    weight_type_name: str | None = Field(default=None, description="負担重量種別")
    is_female_only: bool | None = Field(default=None, description="牝馬限定戦か")
    grade_code: str | None = Field(default=None, description="グレードコード")
    grade_name: str | None = Field(default=None, description="グレード名")
    distance: int | None = Field(default=None, description="距離。m")
    track_code: str | None = Field(default=None, description="走路コード")
    track_name: str | None = Field(default=None, description="走路名")
    course_division: str | None = Field(default=None, description="コース区分")


class GetGradedRacesOutput(BaseModel):
    """重賞レースの検索結果。"""

    returned_count: int = Field(default=0, description="返却件数")
    truncated: bool = Field(default=False, description="上限による切り詰めがあるか")
    races: list[GradedRaceItem] = Field(description="重賞レース一覧")


_SQL = f"""
WITH matched_races AS MATERIALIZED (
    SELECT
        r.race_id,
        r.race_date,
        r.venue_code,
        r.venue_name,
        r.race_number,
        r.race_name,
        r.scheduled_start_at,
        r.registered_horses,
        r.grade_code,
        r.grade_name,
        r.distance_meters,
        r.track_code,
        r.track_name,
        r.course_division
    FROM jv_data.races AS r
    WHERE (:grade = 'all' OR r.grade_code = :grade OR r.grade_name ILIKE '%' || :grade || '%')
      AND (:racecourse_name = '' OR r.venue_code = :racecourse_name OR r.venue_name ILIKE '%' || :racecourse_name || '%')
      AND (:year = 0 OR r.race_year = :year)
      AND (
          :grade <> 'all'
          OR r.grade_code IN ('A','B','C','F','G','H')
          OR r.grade_name ILIKE 'G%'
      )
      AND (:race_date = '' OR r.race_date = CAST(NULLIF(:race_date, '') AS date))
      AND (NOT :upcoming_only OR r.scheduled_start_at > CAST(:analysis_local AS timestamp))
    ORDER BY r.race_date DESC, r.venue_code, r.race_number
    LIMIT :fetch_limit
)
SELECT
    r.race_id AS race_code,
    r.race_date,
    r.venue_code AS racecourse_code,
    r.venue_name AS racecourse_name,
    r.race_number,
    r.race_name,
    r.scheduled_start_at,
    r.registered_horses AS declared_entry_count,
    cl.age_condition_name,
    cl.weight_type_name,
    cl.is_female_only,
    r.grade_code,
    r.grade_name,
    r.distance_meters AS distance,
    r.track_code,
    r.track_name,
    r.course_division
FROM matched_races AS r
{class_join_sql("r", "cl")}
ORDER BY r.race_date DESC, r.venue_code, r.race_number
"""


def build_get_graded_races_tool(database: JvDataDatabase) -> Callable[..., object]:
    """共有read-only DBを注入したget_graded_races関数を作る。"""

    async def get_graded_races(
        grade: Grade = "all",
        limit: Limit = 50,
        racecourse_name: RacecourseName = "",
        year: Year = 0,
        race_date: Annotated[str, Field(description="開催日 YYYY-MM-DD、today、tomorrow。省略は全日付")] = "",
        upcoming_only: Annotated[bool, Field(description="未発走に限定。日付省略時は今日")] = False,
    ) -> GetGradedRacesOutput:
        """重賞レースを検索する。

        gradeがallの場合はG1からG3（障害含む）を対象にし、競馬場と開催年を追加条件にできる。
        年齢条件・負担重量種別・牝馬限定・コース区分も返す。

        Args:
            grade: G1、G2、G3、L、JG1〜JG3、またはall。
            limit: 返却する最大件数（1〜500）。
            racecourse_name: 競馬場名または2桁コード。
            year: 開催年。0の場合は指定しない。

        Returns:
            条件に一致した重賞レースの行一覧。
        """

        now = now_jst()
        if race_date in {"today", "tomorrow"}:
            race_date = (now.date() + timedelta(days=race_date == "tomorrow")).isoformat()
        elif race_date:
            race_date = date.fromisoformat(race_date).isoformat()
        elif upcoming_only:
            race_date = now.date().isoformat()
        grade_normalized = {
            "G1": "A",
            "GI": "A",
            "G2": "B",
            "GII": "B",
            "G3": "C",
            "GIII": "C",
            "L": "L",
            "LISTED": "L",
            "J.G1": "F",
            "J.G2": "G",
            "J.G3": "H",
            "JG1": "F",
            "JG2": "G",
            "JG3": "H",
        }.get(grade.strip().upper(), grade.strip())
        venue_query = racecourse_name.strip().removesuffix("競馬場")
        effective_limit = max(1, min(limit, 500))
        rows = await fetch_rows(
            database,
            _SQL,
            {
                "grade": grade_normalized,
                "race_date": race_date,
                "upcoming_only": upcoming_only,
                "analysis_local": now.replace(tzinfo=None).isoformat(),
                "fetch_limit": effective_limit + 1,
                "racecourse_name": venue_query,
                "year": year,
            },
        )
        truncated = len(rows) > effective_limit
        rows = rows[:effective_limit]
        for row in rows:
            row["track_name"] = clean_whitespace(row.get("track_name"))
            row["course_division"] = clean_whitespace(row.get("course_division"))
        return GetGradedRacesOutput(races=rows, returned_count=len(rows), truncated=truncated)

    return get_graded_races
