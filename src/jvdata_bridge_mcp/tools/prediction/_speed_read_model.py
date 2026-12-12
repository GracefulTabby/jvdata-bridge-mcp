"""事前計算済み速度指標の対象馬被覆と欠測馬詳細を確認する。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from jvdata_bridge_mcp.database import JvDataDatabase
from jvdata_bridge_mcp.tools._observation_scope import now_jst
from jvdata_bridge_mcp.tools._runtime import fetch_rows
from jvdata_bridge_mcp.tools._text import clean_whitespace
from jvdata_bridge_mcp.tools.prediction._indicator_sql import INDICATOR_MODEL_VERSION

_VALID_SPEED_EXPR = """(
    stored.speed_observation_count BETWEEN 0 AND 5
    AND stored.speed_quality_raw BETWEEN 0.0 AND 1.0
    AND stored.speed_quality_coverage BETWEEN 0.0 AND 1.0
    AND ABS(stored.speed_quality_coverage - stored.speed_observation_count / 5.0) < 0.000000001
    AND (
        (stored.speed_observation_count = 0 AND stored.speed_baseline_level IS NULL)
        OR (stored.speed_observation_count > 0 AND stored.speed_baseline_level IS NOT NULL)
    )
)"""

_COVERAGE_SQL = f"""
WITH target AS (
    SELECT
        r.race_date,
        r.race_date AS history_before_date,
        r.track_code, r.venue_code, r.distance_meters
    FROM jv_data.races AS r
    WHERE r.race_id = :race_code
)
SELECT
    t.history_before_date,
    t.track_code, t.venue_code, t.distance_meters,
    COUNT(DISTINCT c.horse_id) AS target_horses,
    COUNT(DISTINCT stored.horse_id) FILTER (WHERE {_VALID_SPEED_EXPR}) AS available_horses,
    COALESCE(
        jsonb_agg(
            jsonb_build_object(
                'horse_number', c.horse_number,
                'horse_id', c.horse_id,
                'horse_name', c.horse_name,
                'reason', CASE
                    WHEN stored.horse_id IS NULL THEN 'missing_speed_row'
                    ELSE 'invalid_speed_row'
                END
            ) ORDER BY c.horse_number
        ) FILTER (WHERE c.horse_id IS NOT NULL AND (stored.horse_id IS NULL OR NOT ({_VALID_SPEED_EXPR}))),
        '[]'::jsonb
    ) AS missing_horses
FROM target AS t
LEFT JOIN jv_mart.race_cards AS c ON c.race_id = :race_code AND c.horse_number BETWEEN 1 AND 18
LEFT JOIN jv_mart.horse_speed_quality AS stored
  ON stored.race_id = :race_code
 AND stored.race_date = t.race_date
 AND stored.horse_id = c.horse_id
 AND stored.model_version = :speed_model_version
GROUP BY t.history_before_date, t.track_code, t.venue_code, t.distance_meters
"""


class MissingSpeedHorse(BaseModel):
    horse_number: int | None = None
    horse_id: str
    horse_name: str | None = None
    reason: str = "missing_speed_row"


class SpeedQualityStatus(BaseModel):
    race_code: str
    analysis_at: str
    model_version: str
    history_before_date: str | None = None
    track_code: str | None = None
    venue_code: str | None = None
    distance_meters: int | None = None
    declared_entries: int = 0
    available_entries: int = 0
    missing_or_invalid_entries: int = 0
    missing_horses: list[MissingSpeedHorse] = Field(default_factory=list)
    status: Literal["ready", "race_unavailable", "no_declared_entries", "missing_or_invalid_speed_rows"]
    ready: bool
    observation_scope: str = "exact_target_date_and_model; prior_date_aggregation"
    limitations: list[str] = Field(
        default_factory=lambda: [
            "Readiness checks required stored rows, not prediction accuracy or the upstream update schedule.",
            "Declared entries include horses whose current withdrawal status is reported separately.",
        ]
    )


async def get_speed_quality_status(
    database: JvDataDatabase, race_code: str, *, analysis_at: str | None = None
) -> SpeedQualityStatus:
    """不足を例外にせず、欠測馬一覧付きで返す。"""

    rows = await fetch_rows(
        database,
        _COVERAGE_SQL,
        {"race_code": race_code, "speed_model_version": INDICATOR_MODEL_VERSION},
        statement_timeout_seconds=10,
    )
    row = rows[0] if rows else {}
    total = int(row.get("target_horses") or 0)
    available = int(row.get("available_horses") or 0)
    status: Literal["ready", "race_unavailable", "no_declared_entries", "missing_or_invalid_speed_rows"] = (
        "race_unavailable"
        if not rows
        else "no_declared_entries"
        if not total
        else ("ready" if available == total else "missing_or_invalid_speed_rows")
    )
    raw_missing = row.get("missing_horses")
    missing_horses: list[MissingSpeedHorse] = []
    if isinstance(raw_missing, list):
        seen: set[str] = set()
        for entry in raw_missing:
            if not isinstance(entry, dict) or not entry.get("horse_id"):
                continue
            hid = str(entry["horse_id"])
            if hid in seen:
                continue
            seen.add(hid)
            missing_horses.append(
                MissingSpeedHorse(
                    horse_number=int(entry["horse_number"]) if entry.get("horse_number") is not None else None,
                    horse_id=hid,
                    horse_name=clean_whitespace(entry.get("horse_name")),
                    reason=str(entry.get("reason") or "missing_speed_row"),
                )
            )
    return SpeedQualityStatus(
        race_code=race_code,
        analysis_at=analysis_at or now_jst().isoformat(),
        model_version=INDICATOR_MODEL_VERSION,
        history_before_date=str(row["history_before_date"]) if row.get("history_before_date") else None,
        track_code=str(row["track_code"]) if row.get("track_code") is not None else None,
        venue_code=str(row["venue_code"]) if row.get("venue_code") is not None else None,
        distance_meters=int(row["distance_meters"]) if row.get("distance_meters") is not None else None,
        declared_entries=total,
        available_entries=available,
        missing_or_invalid_entries=max(0, total - available),
        missing_horses=missing_horses,
        status=status,
        ready=status == "ready",
    )


async def ensure_speed_quality_available(
    database: JvDataDatabase,
    race_code: str,
) -> None:
    """対象の全馬に同じモデル版・履歴排他日の速度行があることを確認する。"""

    status = await get_speed_quality_status(database, race_code)
    if not status.ready:
        missing_detail = ""
        if status.missing_horses:
            formatted = ", ".join(
                f"#{h.horse_number} {h.horse_name or h.horse_id} ({h.reason})" for h in status.missing_horses
            )
            missing_detail = f" Missing horses: [{formatted}]."
        raise ValueError(
            f"precomputed speed_quality missing or invalid for race_code={race_code}, "
            f"history_before_date={status.history_before_date}, model_version={INDICATOR_MODEL_VERSION}: "
            f"missing {status.missing_or_invalid_entries} of {status.declared_entries} declared entries; "
            f"status={status.status}.{missing_detail} Use prediction_model_status for prerequisites or "
            "allow_partial_speed=true where supported; race_forecast_context remains available."
        )
