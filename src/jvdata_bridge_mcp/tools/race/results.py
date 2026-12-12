"""確定レース結果と公式払戻を直接SQLで取得するMCPツール。"""

from __future__ import annotations

from typing import Annotated, Callable

from pydantic import BaseModel, ConfigDict, Field

from jvdata_bridge_mcp.database import JvDataDatabase
from jvdata_bridge_mcp.tools._result_policy import ResultScope, include_provisional
from jvdata_bridge_mcp.tools._runtime import fetch_rows
from jvdata_bridge_mcp.tools._text import clean_person_name, clean_sentinel_name
from jvdata_bridge_mcp.tools.pace._normalization import normalized_running_style_sql
from jvdata_bridge_mcp.tools.race._ledger import runner_status

RaceCode = Annotated[str, Field(description="取得対象レースのレースコード。省略時は他の条件で検索")]
RaceName = Annotated[str, Field(description="レース名による部分一致検索条件")]
Year = Annotated[int, Field(description="開催年。0の場合は年で絞り込まない")]


class RacePayoutItem(BaseModel):
    """公式払戻金1件。"""

    model_config = ConfigDict(extra="forbid")

    bet_type: str = Field(description="券種")
    combination: str = Field(description="的中組合せ")
    payout_amount_yen: int | None = Field(default=None, description="払戻金（100円あたり）。円")
    popularity: int | None = Field(default=None, description="人気順")
    is_refund: bool | None = Field(default=None, description="返還ありか")


class RaceResultItem(BaseModel):
    """確定レース結果の1件。"""

    model_config = ConfigDict(extra="forbid")

    race_code: str = Field(description="レースコード")
    race_date: str | None = Field(default=None, description="開催日")
    racecourse_code: str | None = Field(default=None, description="競馬場コード")
    racecourse_name: str | None = Field(default=None, description="競馬場名")
    race_number: int | None = Field(default=None, description="レース番号")
    race_name: str | None = Field(default=None, description="レース名")
    frame_number: int | None = Field(default=None, description="枠番")
    horse_number: int | None = Field(default=None, description="馬番")
    horse_id: str | None = Field(default=None, description="競走馬ID")
    horse_name: str | None = Field(default=None, description="馬名")
    sex_name: str | None = Field(default=None, description="性別")
    horse_age: int | None = Field(default=None, description="馬齢")
    jockey_id: str | None = Field(default=None, description="騎手ID")
    jockey_name: str | None = Field(default=None, description="騎手名")
    trainer_name: str | None = Field(default=None, description="調教師名")
    assigned_weight_kg: float | None = Field(default=None, description="負担重量。kg")
    body_weight_kg: int | None = Field(default=None, description="馬体重。kg")
    body_weight_change_kg: int | None = Field(default=None, description="前走比馬体重増減。kg")
    abnormality_code: str | None = None
    abnormality_name: str | None = None
    runner_status: str = "not_confirmed"
    finish_position: int | None = Field(default=None, description="着順")
    elapsed_seconds: float | None = Field(default=None, description="走破タイム。秒")
    time_difference_seconds: float | None = Field(default=None, description="1着馬との着差。秒")
    margin_name: str | None = Field(default=None, description="着差表記")
    last_three_furlongs_seconds: float | None = Field(default=None, description="上がり3ハロン。秒")
    corner_1_position: int | None = Field(default=None, description="1コーナー通過順位")
    corner_2_position: int | None = Field(default=None, description="2コーナー通過順位")
    corner_3_position: int | None = Field(default=None, description="3コーナー通過順位")
    corner_4_position: int | None = Field(default=None, description="4コーナー通過順位")
    running_style: str | None = Field(default=None, description="正規化脚質")
    final_win_odds: float | None = Field(default=None, description="最終単勝オッズ")
    final_win_popularity: int | None = Field(default=None, description="最終単勝人気")
    is_final_result: bool | None = Field(default=None, description="確定結果か")
    is_complete_result: bool | None = None
    result_stage_code: str | None = None
    result_status_code: str | None = None
    is_starter: bool | None = Field(default=None, description="出走馬か")
    is_finisher: bool | None = Field(default=None, description="完走馬か")


class GetRaceResultsOutput(BaseModel):
    """確定着順、騎手・馬体重・着差・通過順・オッズ、公式払戻を含むレース結果一覧。"""

    result_scope: str = "confirmed_finishers"
    returned_rows: int = 0
    effective_limit: int = 1000
    truncated: bool = False
    status_counts_scope: str = "returned_rows"
    status_counts: dict[str, int] = Field(default_factory=dict)
    result_policy: str = "complete"
    provisional_rows: int = 0
    results: list[RaceResultItem] = Field(description="レース結果一覧")
    payouts: list[RacePayoutItem] = Field(default_factory=list, description="対象レース指定時の公式払戻金一覧")


_STYLE_SQL = normalized_running_style_sql("rr.running_style_code")

_SQL = f"""
SELECT
    rr.race_id AS race_code,
    rr.race_date,
    rr.venue_code AS racecourse_code,
    rr.venue_name AS racecourse_name,
    rr.race_number,
    rr.race_name,
    re.frame_number,
    rr.horse_number,
    rr.horse_id,
    rr.horse_name,
    re.sex_name,
    re.horse_age,
    re.jockey_id,
    re.jockey_name,
    re.trainer_name,
    re.assigned_weight_kg,
    re.body_weight_kg,
    re.body_weight_change_kg,
    rr.finish_position,
    rr.elapsed_seconds,
    rr.time_difference_seconds,
    m.name AS margin_name,
    rr.last_three_furlongs_seconds,
    rr.corner_1_position,
    rr.corner_2_position,
    rr.corner_3_position,
    rr.corner_4_position,
    {_STYLE_SQL} AS running_style,
    rr.final_win_odds,
    rr.final_win_popularity,
    rr.is_final_result,
    rr.is_starter,
    rr.is_finisher, rr.abnormality_code, rr.abnormality_name,
    rr.is_complete_result, rr.result_stage_code, rr.result_status_code
FROM jv_mart.race_results AS rr
LEFT JOIN jv_data.race_entries AS re
  ON re.race_id = rr.race_id AND re.horse_number = rr.horse_number
LEFT JOIN jv_ref.code_2102_margins AS m
  ON m.code = rr.margin_code
WHERE (:race_code = '' OR rr.race_id = :race_code)
  AND (:race_name = '' OR rr.race_name ILIKE '%' || :race_name || '%')
  AND (:year = 0 OR EXTRACT(YEAR FROM rr.race_date) = :year)
  AND (rr.is_final_result IS TRUE OR (:include_provisional AND rr.is_complete_result IS TRUE
       AND rr.result_status_code='provisional_complete'))
  AND rr.is_starter IS TRUE
  AND rr.is_finisher IS TRUE
ORDER BY rr.race_date DESC, rr.race_id, rr.finish_position NULLS LAST, rr.horse_number
LIMIT :limit
"""


_ALL_SQL = f"""
WITH cards AS MATERIALIZED (
 SELECT DISTINCT ON (c.race_id,c.horse_number) c.* FROM jv_mart.race_cards c
 WHERE (:race_code = '' OR c.race_id = :race_code)
   AND (:race_name = '' OR c.race_name ILIKE '%' || :race_name || '%')
   AND (:year = 0 OR EXTRACT(YEAR FROM c.race_date) = :year)
 ORDER BY c.race_id,c.horse_number
)
SELECT c.race_id AS race_code, c.race_date, c.venue_code AS racecourse_code, c.venue_name AS racecourse_name,
 c.race_number, c.race_name, c.frame_number, c.horse_number, c.horse_id, c.horse_name,
 c.sex_name, c.horse_age, c.jockey_id, c.jockey_name, c.trainer_name, c.assigned_weight_kg,
 COALESCE(re.body_weight_kg, c.body_weight_kg) AS body_weight_kg,
 COALESCE(re.body_weight_change_kg, c.body_weight_change_kg) AS body_weight_change_kg,
 rr.finish_position, rr.elapsed_seconds, rr.time_difference_seconds, m.name AS margin_name,
 rr.last_three_furlongs_seconds,
 rr.corner_1_position, rr.corner_2_position, rr.corner_3_position, rr.corner_4_position,
 CASE WHEN rr.running_style_code IS NOT NULL THEN {_STYLE_SQL} ELSE NULL END AS running_style,
 rr.final_win_odds, rr.final_win_popularity,
 rr.is_final_result, rr.is_starter, rr.is_finisher, rr.is_complete_result, rr.result_stage_code, rr.result_status_code,
 COALESCE(rr.abnormality_code, c.abnormality_code) AS abnormality_code,
 COALESCE(rr.abnormality_name, c.abnormality_name) AS abnormality_name
FROM cards c
LEFT JOIN jv_data.race_entries re ON re.race_id = c.race_id AND re.horse_number = c.horse_number
LEFT JOIN LATERAL (
 SELECT * FROM jv_mart.race_results r WHERE r.race_id = c.race_id AND r.horse_id = c.horse_id
 ORDER BY r.source_record_id LIMIT 1
) rr ON TRUE
LEFT JOIN jv_ref.code_2102_margins AS m ON m.code = rr.margin_code
ORDER BY c.race_date DESC, c.race_id, c.horse_number LIMIT :limit
"""

_PAYOUTS_SQL = """
SELECT bet_type, combination, payout_amount_yen, popularity, is_refund
FROM jv_mart.payouts
WHERE race_id = :race_code
  AND is_not_established IS NOT TRUE
ORDER BY bet_type, popularity NULLS LAST, combination
"""


def build_get_race_results_tool(database: JvDataDatabase) -> Callable[..., object]:
    """共有read-only DBを注入したget_race_results関数を作る。"""

    async def get_race_results(
        race_code: RaceCode = "",
        race_name: RaceName = "",
        year: Year = 0,
        include_all_entries: Annotated[bool, Field(description="取消・除外・中止・未確定も含む全頭台帳")] = False,
        result_scope: ResultScope = "complete",
    ) -> GetRaceResultsOutput:
        """完全なレース結果と公式払戻金を取得する。全頭揃った速報は状態付きで返す。

        result_scope=officialは成績段階だけ。include_all_entries=trueは部分速報・未確定・取消も含む全頭台帳。

        レースコードを指定した場合はそのレースの着順・騎手・馬体重・通過順・上がり3F・着差・単勝結果と
        公式払戻金を返す。指定しない場合はレース名と開催年で検索する。

        Args:
            race_code: 取得対象レースのレースコード。
            race_name: レース名の部分一致条件。
            year: 開催年。0の場合は指定しない。

        Returns:
            確定結果と公式払戻の行一覧。
        """

        rows = await fetch_rows(
            database,
            _ALL_SQL if include_all_entries else _SQL,
            {
                "race_code": race_code,
                "race_name": race_name,
                "year": year,
                "limit": 1_001,
                "include_provisional": include_provisional(result_scope),
            },
        )
        truncated = len(rows) > 1000
        rows = rows[:1000]
        counts: dict[str, int] = {}
        for row in rows:
            status = runner_status(row)
            row["runner_status"] = status
            row["abnormality_name"] = clean_sentinel_name(row.get("abnormality_name"))
            row["margin_name"] = clean_sentinel_name(row.get("margin_name"))
            row["jockey_name"] = clean_person_name(row.get("jockey_name"))
            row["trainer_name"] = clean_person_name(row.get("trainer_name"))
            counts[status] = counts.get(status, 0) + 1

        payouts: list[dict[str, object]] = []
        if race_code and rows:
            payouts = await fetch_rows(database, _PAYOUTS_SQL, {"race_code": race_code})

        return GetRaceResultsOutput(
            results=rows,
            payouts=payouts,
            result_policy="all_stages_ledger" if include_all_entries else result_scope,
            provisional_rows=sum(
                row.get("is_final_result") is False and row.get("is_complete_result") is True for row in rows
            ),
            status_counts=counts,
            returned_rows=len(rows),
            truncated=truncated,
            result_scope="all_declared_entries"
            if include_all_entries
            else "complete_finishers"
            if result_scope == "complete"
            else "confirmed_finishers",
        )

    return get_race_results
