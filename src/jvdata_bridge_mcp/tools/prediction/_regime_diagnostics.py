"""各出走馬の事前日完了走に基づくPCI・ラップ帯別縮小品質診断。"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from jvdata_bridge_mcp.tools._runtime import fetch_rows
from jvdata_bridge_mcp.tools.race._laps import classify_lap_regime, compute_pci, compute_rpci


class PaceRegimeDiagnostics(BaseModel):
    """対象日前までの確定走から算出した前傾持続戦・後傾瞬発戦別の縮小着順品質診断。"""

    model_config = ConfigDict(extra="forbid")

    historical_mean_pci: float | None = Field(default=None, description="過去完了平地走の平均PCI")
    sustained_pace_starts: int = Field(default=0, description="過去RPCI 48未満の前傾持続戦出走数")
    sustained_pace_quality: float | None = Field(
        default=None,
        description="前傾持続戦でのベイズ縮小着順品質（0〜1、事前値0.5・強度3）",
    )
    closing_sprint_starts: int = Field(default=0, description="過去RPCI 52超の後傾瞬発戦出走数")
    closing_sprint_quality: float | None = Field(
        default=None,
        description="後傾瞬発戦でのベイズ縮小着順品質（0〜1、事前値0.5・強度3）",
    )
    regime_tilt_direction: str = Field(
        default="insufficient_lap_history",
        description="sustained_pace_leaning / closing_sprint_leaning / balanced / insufficient_lap_history",
    )


_SQL = """
WITH target AS (
    SELECT race_id, race_date
    FROM jv_data.races
    WHERE race_id = :race_code
), target_cards AS MATERIALIZED (
    SELECT DISTINCT ON (c.horse_id)
        c.horse_id
    FROM jv_mart.race_cards AS c
    WHERE c.race_id = :race_code
      AND c.horse_id IS NOT NULL
    ORDER BY c.horse_id, c.horse_number
), prior_runs AS MATERIALIZED (
    SELECT
        tc.horse_id,
        pr.past_race_id,
        pr.track_code,
        pr.distance_meters,
        pr.finish_position,
        pr.elapsed_seconds,
        pr.last_three_furlongs_seconds,
        pr.run_rank
    FROM target_cards AS tc
    CROSS JOIN target AS t
    JOIN LATERAL (
        SELECT
            h.race_id AS past_race_id,
            h.track_code,
            h.distance_meters,
            h.finish_position,
            h.elapsed_seconds,
            h.last_three_furlongs_seconds,
            ROW_NUMBER() OVER (ORDER BY h.race_date DESC, h.race_id DESC) AS run_rank
        FROM jv_mart.horse_runs AS h
        WHERE h.horse_id = tc.horse_id
          AND h.race_id <> :race_code
          AND h.race_date < t.race_date
          AND h.is_final_result IS TRUE
          AND h.is_complete_result IS TRUE
          AND h.is_starter IS TRUE
          AND h.is_finisher IS TRUE
          AND LEFT(COALESCE(h.track_code, ''), 1) IN ('1', '2')
        ORDER BY h.race_date DESC, h.race_id DESC
        LIMIT 15
    ) AS pr ON TRUE
), race_laps AS MATERIALIZED (
    SELECT l.race_id, array_agg(l.lap_seconds ORDER BY l.lap_number) AS values
    FROM jv_data.race_laps AS l
    WHERE l.race_id = ANY(ARRAY(SELECT DISTINCT past_race_id FROM prior_runs))
      AND l.lap_seconds > 0
    GROUP BY l.race_id
)
SELECT
    p.horse_id,
    p.past_race_id,
    p.track_code,
    p.distance_meters,
    p.finish_position,
    p.elapsed_seconds,
    p.last_three_furlongs_seconds,
    r.starters,
    NULLIF(r.last_three_furlongs_seconds, 0) AS race_back_3f,
    rl.values AS race_laps
FROM prior_runs AS p
LEFT JOIN jv_data.races AS r ON r.race_id = p.past_race_id
LEFT JOIN race_laps AS rl ON rl.race_id = p.past_race_id
ORDER BY p.horse_id, p.run_rank
"""


def _shrunk_quality(qualities: list[float]) -> float | None:
    if not qualities:
        return None
    prior = 0.5
    strength = 3.0
    return round((sum(qualities) + prior * strength) / (len(qualities) + strength), 4)


def _classify_tilt(
    mean_pci: float | None,
    sus_starts: int,
    sus_quality: float | None,
    spr_starts: int,
    spr_quality: float | None,
    pci_count: int,
) -> str:
    if sus_quality is not None and spr_quality is not None:
        diff = sus_quality - spr_quality
        if diff >= 0.06:
            return "sustained_pace_leaning"
        if diff <= -0.06:
            return "closing_sprint_leaning"
        return "balanced"
    if sus_starts >= 2 and sus_quality is not None and sus_quality >= 0.55:
        return "sustained_pace_leaning"
    if spr_starts >= 2 and spr_quality is not None and spr_quality >= 0.55:
        return "closing_sprint_leaning"
    if sus_starts + spr_starts >= 2 or pci_count >= 2:
        if mean_pci is not None and mean_pci < 48.0:
            return "sustained_pace_leaning"
        if mean_pci is not None and mean_pci > 52.0:
            return "closing_sprint_leaning"
        return "balanced"
    return "insufficient_lap_history"


def build_regime_diagnostics(items: list[dict[str, Any]]) -> PaceRegimeDiagnostics:
    """単一馬の事前完了走列からPCI・ラップ帯別診断を構築する。"""

    pcis: list[float] = []
    sustained_qualities: list[float] = []
    sprint_qualities: list[float] = []
    for item in items:
        dist = int(item["distance_meters"]) if item.get("distance_meters") is not None else None
        track = str(item["track_code"]) if item.get("track_code") is not None else None
        pci = compute_pci(
            dist,
            float(item["elapsed_seconds"]) if item.get("elapsed_seconds") is not None else None,
            float(item["last_three_furlongs_seconds"])
            if item.get("last_three_furlongs_seconds") is not None
            else None,
            track,
        )
        if pci is not None:
            pcis.append(pci)
        rpci = compute_rpci(
            dist,
            track,
            item.get("race_laps"),
            back_3f_seconds=float(item["race_back_3f"]) if item.get("race_back_3f") is not None else None,
        )
        regime = classify_lap_regime(rpci)
        starters = item.get("starters")
        finish = item.get("finish_position")
        if regime in {"sustained_pace", "closing_sprint"} and starters and finish and int(starters) > 1:
            quality = max(0.0, min(1.0, (int(starters) - int(finish)) / (int(starters) - 1)))
            if regime == "sustained_pace":
                sustained_qualities.append(quality)
            else:
                sprint_qualities.append(quality)
    mean_pci = round(sum(pcis) / len(pcis), 2) if pcis else None
    sus_q = _shrunk_quality(sustained_qualities)
    spr_q = _shrunk_quality(sprint_qualities)
    tilt = _classify_tilt(mean_pci, len(sustained_qualities), sus_q, len(sprint_qualities), spr_q, len(pcis))
    return PaceRegimeDiagnostics(
        historical_mean_pci=mean_pci,
        sustained_pace_starts=len(sustained_qualities),
        sustained_pace_quality=sus_q,
        closing_sprint_starts=len(sprint_qualities),
        closing_sprint_quality=spr_q,
        regime_tilt_direction=tilt,
    )


async def fetch_pace_regime_diagnostics(database: object, race_code: str) -> dict[str, PaceRegimeDiagnostics]:
    """対象日前までの完了平地走に基づくラップ帯別診断をhorse_idごとに返す。"""

    if not hasattr(database, "read_connection"):
        return {}
    rows = await fetch_rows(database, _SQL, {"race_code": race_code}, disable_jit=True)
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[str(row["horse_id"])].append(row)
    return {horse_id: build_regime_diagnostics(items) for horse_id, items in grouped.items()}
