"""枠並び・先行圧・距離伸縮・過去PCI/RPCI実績を統合した戦術分岐ツリー。"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from jvdata_bridge_mcp.tools._race_boundary import before_target_race_sql
from jvdata_bridge_mcp.tools._runtime import fetch_rows
from jvdata_bridge_mcp.tools.prediction.positions import HorsePositionScenario
from jvdata_bridge_mcp.tools.race._laps import classify_lap_regime, compute_pci, compute_rpci

TURF_START_DIRT_COURSES: frozenset[tuple[str, int]] = frozenset(
    {
        ("06", 1200),  # 中山ダ1200m
        ("05", 1600),  # 東京ダ1600m
        ("07", 1400),  # 中京ダ1400m
        ("09", 1400),  # 阪神ダ1400m
        ("08", 1400),  # 京都ダ1400m
        ("04", 1200),  # 新潟ダ1200m
        ("03", 1150),  # 福島ダ1150m
        ("10", 1000),  # 小倉ダ1000m
    }
)


class RunnerTacticalGeometry(BaseModel):
    """枠並びと過去ラップ実績から整理した各馬の戦術プロファイル。"""

    model_config = ConfigDict(extra="forbid")

    horse_number: int = Field(description="馬番")
    horse_name: str = Field(description="馬名")
    frame_number: int | None = Field(default=None, description="枠番")
    early_expected_rank: float = Field(description="最初の記録コーナーの期待順位")
    early_lead_probability: float = Field(description="最初の記録コーナーの先頭確率")
    early_top3_probability: float = Field(description="最初の記録コーナーの前3頭確率")
    fourth_expected_rank: float = Field(description="4コーナーの期待順位")
    inside_faster_early_count: int = Field(description="内枠側で自身より先手を取りやすい馬の頭数")
    outside_faster_early_count: int = Field(description="外枠側で序盤前3頭率が高く被せ圧力となる馬の頭数")
    distance_delta_meters: int | None = Field(default=None, description="前走からの距離増減。m")
    surface_switched: bool | None = Field(default=None, description="前走からの芝ダ替わり有無")
    historical_mean_pci: float | None = Field(default=None, description="直近完了平地走の平均PCI")
    sustained_regime_starts: int = Field(default=0, description="過去RPCI 48未満の前傾持続戦出走数")
    sustained_regime_top3: int = Field(default=0, description="過去RPCI 48未満の前傾持続戦3着内数")
    balanced_regime_starts: int = Field(default=0, description="過去RPCI 48〜52の平均ペース戦出走数")
    balanced_regime_top3: int = Field(default=0, description="過去RPCI 48〜52の平均ペース戦3着内数")
    sprint_regime_starts: int = Field(default=0, description="過去RPCI 52超の後傾瞬発戦出走数")
    sprint_regime_top3: int = Field(default=0, description="過去RPCI 52超の後傾瞬発戦3着内数")
    tactical_tags: list[str] = Field(default_factory=list, description="枠順・距離替わり・ラップ適性の構造タグ")


class TacticalRunnerMatch(BaseModel):
    """特定展開枝で浮上する有利馬と根拠。"""

    model_config = ConfigDict(extra="forbid")

    horse_number: int = Field(description="馬番")
    horse_name: str = Field(description="馬名")
    match_reasons: list[str] = Field(default_factory=list, description="この枝で浮上する根拠")
    early_expected_rank: float | None = Field(default=None, description="基準モデル最初の記録コーナー期待順位")
    fourth_expected_rank: float | None = Field(default=None, description="基準モデル4コーナー期待順位")
    historical_mean_pci: float | None = Field(default=None, description="過去平均PCI")
    regime_starts: int = Field(default=0, description="この枝が想定するラップ帯の過去出走数")
    regime_top3: int = Field(default=0, description="この枝が想定するラップ帯の過去3着内数")


class TacticalRunnerRisk(BaseModel):
    """特定展開枝で不利・崩壊リスクを負う馬。"""

    model_config = ConfigDict(extra="forbid")

    horse_number: int = Field(description="馬番")
    horse_name: str = Field(description="馬名")
    risk_tags: list[str] = Field(default_factory=list, description="この枝で生じる戦術リスク")


class TacticalBranch(BaseModel):
    """序盤の主導権争い・ラップ変容・4角隊列・有利馬を束ねた条件付き展開仮説。"""

    model_config = ConfigDict(extra="forbid")

    branch_id: str = Field(description="展開仮説の識別子")
    branch_role: str = Field(
        description="構造位置付け（primary_structural_hypothesis / counter_structural_hypothesis / tail_volatility_hypothesis）"
    )
    title: str = Field(description="展開仮説の要約タイトル")
    anchor_horse_numbers: list[int] = Field(default_factory=list, description="この展開枝の起点となる馬番")
    trigger_conditions: list[str] = Field(
        default_factory=list, description="この枝が発生する枠並び・騎手・距離トリガー"
    )
    position_model_support: dict[str, float] = Field(
        default_factory=dict, description="位置分布モデルが出力する生指標の参照値（枝の発生確率ではない）"
    )
    projected_lap_regime: str = Field(description="想定ラップ構造（sustained_pace / balanced_pace / closing_sprint）")
    expected_rpci_direction: str = Field(
        description="コース基準RPCIとの相対方向（lower_than_course_baseline / near_course_baseline / higher_than_course_baseline）"
    )
    fourth_corner_tactical_dynamics: str = Field(description="序盤の攻防から想定される4コーナーまでの隊列変化")
    favored_runners: list[TacticalRunnerMatch] = Field(default_factory=list, description="この展開枝で有利となる候補")
    vulnerable_runners: list[TacticalRunnerRisk] = Field(
        default_factory=list, description="この展開枝で不利になりやすい馬"
    )


class TacticalScenarioTree(BaseModel):
    """枠並び・距離変化・過去PCI/RPCI適性に基づく非確率的戦術シナリオツリー。"""

    model_config = ConfigDict(extra="forbid")

    semantics: str = Field(
        default="deterministic_pre_race_tactical_hypotheses; branch_probabilities_not_estimated",
        description="展開仮説の位置付け。各枝の確率は推定せず事実・位置モデル指標と分離する",
    )
    course_baseline_rpci: float | None = Field(default=None, description="同コース過去完了レースの平均RPCI")
    course_baseline_lap_regime: str | None = Field(default=None, description="同コース基準ラップ特性")
    is_turf_start_dirt: bool = Field(default=False, description="芝発走ダート外枠加速コースに該当するか")
    pace_pressure_index: float | None = Field(default=None, description="序盤ペース圧指数")
    lead_uncertainty_index: float | None = Field(default=None, description="逃げ主導権の不確実性指数（0〜1）")
    gate_geometry: list[RunnerTacticalGeometry] = Field(
        default_factory=list, description="全出走馬の枠並び・ラップ適性"
    )
    branches: list[TacticalBranch] = Field(default_factory=list, description="2〜4本の条件付き戦術分岐仮説")
    counterfactual_audit_questions: list[str] = Field(
        default_factory=list, description="反証監査（Devil's Advocate）で確認すべき具体的論点"
    )


_COURSE_LAPS_SQL = f"""
WITH target AS (
    SELECT race_id, race_date, venue_code, track_code, distance_meters
    FROM jv_data.races
    WHERE race_id = :race_code
), prior_races AS MATERIALIZED (
    SELECT
        r.race_id,
        r.race_date,
        r.distance_meters,
        r.track_code,
        NULLIF(r.last_three_furlongs_seconds, 0) AS back_3f
    FROM jv_data.races AS r
    CROSS JOIN target AS t
    WHERE r.venue_code = t.venue_code
      AND r.track_code = t.track_code
      AND r.distance_meters = t.distance_meters
      AND {before_target_race_sql("r", "t.race_date")}
      AND r.is_complete_result IS TRUE
      AND r.starters > 0
      AND r.data_stage_code IN ('4', '5', '6', '7')
    ORDER BY r.race_date DESC, r.race_id DESC
    LIMIT 200
), lap_arrays AS MATERIALIZED (
    SELECT l.race_id, array_agg(l.lap_seconds ORDER BY l.lap_number) AS race_laps
    FROM jv_data.race_laps AS l
    WHERE l.race_id = ANY(ARRAY(SELECT race_id FROM prior_races))
      AND l.lap_seconds > 0
    GROUP BY l.race_id
)
SELECT
    t.venue_code,
    t.track_code,
    t.distance_meters,
    pr.race_id AS sample_race_id,
    pr.distance_meters AS sample_distance_meters,
    pr.track_code AS sample_track_code,
    pr.back_3f,
    la.race_laps
FROM target AS t
LEFT JOIN prior_races AS pr ON TRUE
LEFT JOIN lap_arrays AS la ON la.race_id = pr.race_id
"""


_RUNNER_PRIOR_LAPS_SQL = f"""
WITH target AS (
    SELECT race_id, race_date, track_code, distance_meters
    FROM jv_data.races
    WHERE race_id = :race_code
), target_cards AS MATERIALIZED (
    SELECT DISTINCT ON (c.race_id, c.horse_number)
        c.horse_number,
        c.horse_id,
        c.frame_number
    FROM jv_mart.race_cards AS c
    WHERE c.race_id = :race_code
      AND c.horse_number IS NOT NULL
    ORDER BY c.race_id, c.horse_number, c.horse_id
), limited_runs AS MATERIALIZED (
    SELECT
        tc.horse_number,
        tc.frame_number,
        pr.past_race_id,
        pr.past_track_code,
        pr.past_distance_meters,
        pr.finish_position,
        pr.elapsed_seconds,
        pr.last_three_furlongs_seconds,
        ROW_NUMBER() OVER (
            PARTITION BY tc.horse_number
            ORDER BY pr.past_race_date DESC NULLS LAST, pr.past_race_id DESC NULLS LAST
        ) AS run_rank
    FROM target_cards AS tc
    CROSS JOIN target AS t
    LEFT JOIN LATERAL (
        SELECT
            h.race_id AS past_race_id,
            h.race_date AS past_race_date,
            h.track_code AS past_track_code,
            h.distance_meters AS past_distance_meters,
            h.finish_position,
            h.elapsed_seconds,
            h.last_three_furlongs_seconds
        FROM jv_mart.horse_runs AS h
        WHERE h.horse_id = tc.horse_id
          AND {before_target_race_sql("h", "t.race_date")}
          AND (h.is_final_result IS TRUE OR h.result_status_code = 'provisional_complete')
          AND h.is_complete_result IS TRUE
          AND h.is_starter IS TRUE
          AND h.is_finisher IS TRUE
          AND LEFT(COALESCE(h.track_code, ''), 1) IN ('1', '2')
        ORDER BY h.race_date DESC, h.race_id DESC
        LIMIT 10
    ) AS pr ON TRUE
), lap_arrays AS MATERIALIZED (
    SELECT l.race_id, array_agg(l.lap_seconds ORDER BY l.lap_number) AS race_laps
    FROM jv_data.race_laps AS l
    WHERE l.race_id = ANY(ARRAY(SELECT DISTINCT past_race_id FROM limited_runs WHERE past_race_id IS NOT NULL))
      AND l.lap_seconds > 0
    GROUP BY l.race_id
)
SELECT
    lr.horse_number,
    lr.frame_number,
    t.track_code AS target_track_code,
    t.distance_meters AS target_distance_meters,
    lr.run_rank,
    lr.past_race_id,
    lr.past_track_code,
    lr.past_distance_meters,
    lr.finish_position,
    lr.elapsed_seconds,
    lr.last_three_furlongs_seconds,
    NULLIF(pr.last_three_furlongs_seconds, 0) AS race_back_3f,
    la.race_laps
FROM limited_runs AS lr
CROSS JOIN target AS t
LEFT JOIN jv_data.races AS pr ON pr.race_id = lr.past_race_id
LEFT JOIN lap_arrays AS la ON la.race_id = lr.past_race_id
ORDER BY lr.horse_number, lr.run_rank NULLS LAST
"""


async def fetch_prior_tactical_context(database: object, race_code: str) -> dict[str, Any]:
    """対象コースの平均RPCIと、各出走馬の事前距離替わり・PCI/RPCI成績を取得する。"""

    if not hasattr(database, "read_connection"):
        return {}
    course_rows = await fetch_rows(database, _COURSE_LAPS_SQL, {"race_code": race_code}, disable_jit=True)
    if not course_rows:
        return {}
    first = course_rows[0]
    venue_code = str(first.get("venue_code") or "")
    track_code = str(first.get("track_code") or "")
    distance_meters = int(first["distance_meters"]) if first.get("distance_meters") is not None else None
    surface = "dirt" if track_code.startswith("2") else "turf"
    rpci_values: list[float] = []
    for row in course_rows:
        if row.get("sample_race_id") is None:
            continue
        rpci = compute_rpci(
            int(row["sample_distance_meters"]) if row.get("sample_distance_meters") is not None else None,
            str(row["sample_track_code"]) if row.get("sample_track_code") is not None else None,
            row.get("race_laps"),
            back_3f_seconds=float(row["back_3f"]) if row.get("back_3f") is not None else None,
        )
        if rpci is not None:
            rpci_values.append(rpci)
    baseline_rpci = round(sum(rpci_values) / len(rpci_values), 2) if rpci_values else None
    runner_rows = await fetch_rows(database, _RUNNER_PRIOR_LAPS_SQL, {"race_code": race_code}, disable_jit=True)
    grouped: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in runner_rows:
        grouped[int(row["horse_number"])].append(row)
    runners: dict[int, dict[str, Any]] = {}
    for horse_number, items in grouped.items():
        head = items[0]
        frame_number = int(head["frame_number"]) if head.get("frame_number") is not None else None
        distance_delta: int | None = None
        surface_switched: bool | None = None
        pcis: list[float] = []
        regimes: dict[str, list[int]] = {
            "sustained_pace": [0, 0],
            "balanced_pace": [0, 0],
            "closing_sprint": [0, 0],
        }
        valid_past = [item for item in items if item.get("past_race_id") is not None]
        if valid_past:
            latest = valid_past[0]
            if distance_meters is not None and latest.get("past_distance_meters") is not None:
                distance_delta = distance_meters - int(latest["past_distance_meters"])
            past_surf = str(latest.get("past_track_code") or "")[:1]
            if track_code[:1] in {"1", "2"} and past_surf in {"1", "2"}:
                surface_switched = track_code[:1] != past_surf
        for item in valid_past:
            past_dist = int(item["past_distance_meters"]) if item.get("past_distance_meters") is not None else None
            past_track = str(item["past_track_code"]) if item.get("past_track_code") is not None else None
            pci = compute_pci(
                past_dist,
                float(item["elapsed_seconds"]) if item.get("elapsed_seconds") is not None else None,
                float(item["last_three_furlongs_seconds"])
                if item.get("last_three_furlongs_seconds") is not None
                else None,
                past_track,
            )
            if pci is not None:
                pcis.append(pci)
            rpci = compute_rpci(
                past_dist,
                past_track,
                item.get("race_laps"),
                back_3f_seconds=float(item["race_back_3f"]) if item.get("race_back_3f") is not None else None,
            )
            regime = classify_lap_regime(rpci)
            if regime in regimes:
                regimes[regime][0] += 1
                finish = item.get("finish_position")
                if finish is not None and int(finish) <= 3:
                    regimes[regime][1] += 1
        runners[horse_number] = {
            "frame_number": frame_number,
            "distance_delta_meters": distance_delta,
            "surface_switched": surface_switched,
            "historical_mean_pci": round(sum(pcis) / len(pcis), 2) if pcis else None,
            "sustained_regime_starts": regimes["sustained_pace"][0],
            "sustained_regime_top3": regimes["sustained_pace"][1],
            "balanced_regime_starts": regimes["balanced_pace"][0],
            "balanced_regime_top3": regimes["balanced_pace"][1],
            "sprint_regime_starts": regimes["closing_sprint"][0],
            "sprint_regime_top3": regimes["closing_sprint"][1],
        }
    return {
        "venue_code": venue_code,
        "track_code": track_code,
        "distance_meters": distance_meters,
        "surface": surface,
        "is_turf_start_dirt": surface == "dirt"
        and distance_meters is not None
        and (venue_code, distance_meters) in TURF_START_DIRT_COURSES,
        "course_baseline_rpci": baseline_rpci,
        "course_baseline_lap_regime": classify_lap_regime(baseline_rpci),
        "runners": runners,
    }


def _extract_pace_pressure_index(scenarios: Sequence[Any]) -> float | None:
    for item in scenarios:
        value = (
            item.get("pace_pressure_index")
            if isinstance(item, Mapping)
            else getattr(item, "pace_pressure_index", None)
        )
        if value is not None:
            return round(float(value), 4)
    return None


def _neighbor_counts(
    target: HorsePositionScenario,
    horses: Sequence[HorsePositionScenario],
) -> tuple[int, int]:
    inside_faster = 0
    outside_faster = 0
    for other in horses:
        if (
            other.horse_number < target.horse_number
            and other.early_top3_probability >= 0.32
            and other.early_expected_rank <= target.early_expected_rank + 0.75
        ):
            inside_faster += 1
        elif (
            other.horse_number > target.horse_number
            and other.early_top3_probability >= 0.32
            and other.early_expected_rank <= target.early_expected_rank + 0.75
        ):
            outside_faster += 1
    return inside_faster, outside_faster


def _runner_tactical_tags(
    horse: HorsePositionScenario,
    *,
    field_size: int,
    surface: str | None,
    is_turf_start_dirt: bool,
    inside_faster: int,
    outside_faster: int,
    runner_ctx: Mapping[str, Any],
    top_leader_number: int,
    second_lead_probability: float,
) -> list[str]:
    tags: list[str] = []
    if (
        horse.horse_number == top_leader_number
        and horse.early_lead_probability >= 0.28
        and outside_faster == 0
        and second_lead_probability < horse.early_lead_probability * 0.65
    ):
        tags.append("lone_speed_candidate")
    if horse.horse_number <= max(3, field_size // 3) and horse.early_top3_probability >= 0.35 and outside_faster >= 1:
        tags.append("pinched_rail_leader")
    if horse.horse_number > field_size // 2 and horse.early_top3_probability >= 0.35 and inside_faster >= 1:
        tags.append("outer_pressing_speed")
    if is_turf_start_dirt and horse.horse_number > field_size // 2 and horse.early_top3_probability >= 0.25:
        tags.append("turf_start_outer_advantage")
    surface_switched = runner_ctx.get("surface_switched")
    if surface == "dirt" and surface_switched is True and horse.horse_number <= max(3, field_size // 3):
        tags.append("dirt_switch_inner_kickback_risk")
    delta = runner_ctx.get("distance_delta_meters")
    if isinstance(delta, int):
        if delta <= -400:
            tags.append("shortening_400m_plus")
        elif delta >= 400:
            tags.append("extension_400m_plus")
    if (horse.historical_makuri_proxy_rate or 0.0) >= 0.15 or (horse.historical_average_advance or 0.0) >= 0.18:
        tags.append("makuri_capable")
    sus_s, sus_t3 = int(runner_ctx.get("sustained_regime_starts", 0)), int(runner_ctx.get("sustained_regime_top3", 0))
    if sus_s >= 1 and sus_t3 / sus_s >= 0.34:
        tags.append("sustained_lap_proven")
    spr_s, spr_t3 = int(runner_ctx.get("sprint_regime_starts", 0)), int(runner_ctx.get("sprint_regime_top3", 0))
    if spr_s >= 1 and spr_t3 / spr_s >= 0.34:
        tags.append("closing_sprint_proven")
    return tags


def _to_match(g: RunnerTacticalGeometry, reasons: list[str], regime: str) -> TacticalRunnerMatch:
    if regime == "sustained_pace":
        starts, top3 = g.sustained_regime_starts, g.sustained_regime_top3
    elif regime == "closing_sprint":
        starts, top3 = g.sprint_regime_starts, g.sprint_regime_top3
    else:
        starts, top3 = g.balanced_regime_starts, g.balanced_regime_top3
    return TacticalRunnerMatch(
        horse_number=g.horse_number,
        horse_name=g.horse_name,
        match_reasons=reasons,
        early_expected_rank=g.early_expected_rank,
        fourth_expected_rank=g.fourth_expected_rank,
        historical_mean_pci=g.historical_mean_pci,
        regime_starts=starts,
        regime_top3=top3,
    )


def _rank_forward_control_favored(
    geometry: Sequence[RunnerTacticalGeometry],
) -> tuple[list[TacticalRunnerMatch], list[TacticalRunnerRisk]]:
    scored: list[tuple[float, TacticalRunnerMatch]] = []
    risks: list[TacticalRunnerRisk] = []
    for g in geometry:
        reasons: list[str] = []
        score = g.early_top3_probability * 2.0 + g.early_lead_probability
        if g.early_top3_probability >= 0.25:
            reasons.append(f"序盤前3頭確率 {g.early_top3_probability:.2f}")
        if g.sprint_regime_top3 > 0:
            reasons.append(f"後傾瞬発戦3着内 {g.sprint_regime_top3}/{g.sprint_regime_starts}")
            score += 0.4 * (g.sprint_regime_top3 / max(1, g.sprint_regime_starts))
        if "lone_speed_candidate" in g.tactical_tags:
            reasons.append("外からの競り掛け乏しい単騎候補")
            score += 0.6
        if g.fourth_expected_rank <= max(4.5, len(geometry) * 0.35):
            reasons.append(f"4角期待順位 {g.fourth_expected_rank:.1f}番手")
            score += 0.3
        if reasons:
            scored.append((score, _to_match(g, reasons, "closing_sprint")))
        if g.early_expected_rank > max(6.0, len(geometry) * 0.65) and g.fourth_expected_rank > len(geometry) * 0.55:
            risks.append(
                TacticalRunnerRisk(
                    horse_number=g.horse_number,
                    horse_name=g.horse_name,
                    risk_tags=[
                        "slow_rear_position_trap",
                        f"4角想定{g.fourth_expected_rank:.1f}番手で前残り展開に届きにくい",
                    ],
                )
            )
    scored.sort(key=lambda pair: (-pair[0], pair[1].horse_number))
    return [item for _, item in scored[:5]], risks[:5]


def _rank_sustained_pressure_favored(
    geometry: Sequence[RunnerTacticalGeometry],
) -> tuple[list[TacticalRunnerMatch], list[TacticalRunnerRisk]]:
    scored: list[tuple[float, TacticalRunnerMatch]] = []
    risks: list[TacticalRunnerRisk] = []
    field_size = len(geometry)
    for g in geometry:
        reasons: list[str] = []
        score = 0.0
        if g.sustained_regime_top3 > 0:
            rate = g.sustained_regime_top3 / max(1, g.sustained_regime_starts)
            reasons.append(f"前傾持続戦3着内 {g.sustained_regime_top3}/{g.sustained_regime_starts}")
            score += 1.2 + rate
        if "shortening_400m_plus" in g.tactical_tags:
            reasons.append(f"400m以上短縮（{g.distance_delta_meters}m）の追走耐性")
            score += 0.7
        if g.early_expected_rank > max(3.5, field_size * 0.3) and g.fourth_expected_rank < g.early_expected_rank - 0.8:
            reasons.append(f"1C {g.early_expected_rank:.1f}→4C {g.fourth_expected_rank:.1f} の押上げ脚")
            score += 0.8
        if g.historical_mean_pci is not None and g.historical_mean_pci < 49.0:
            reasons.append(f"平均PCI {g.historical_mean_pci:.1f} の持続ラップ耐性")
            score += 0.5
        if reasons:
            scored.append((score, _to_match(g, reasons, "sustained_pace")))
        if "pinched_rail_leader" in g.tactical_tags or (
            "outer_pressing_speed" in g.tactical_tags and g.early_top3_probability >= 0.45
        ):
            tags = ["front_pace_attrition_risk"]
            if "pinched_rail_leader" in g.tactical_tags:
                tags.append(f"外枠先手馬{g.outside_faster_early_count}頭から被される先行消耗リスク")
            else:
                tags.append(f"内枠先手馬{g.inside_faster_early_count}頭との外被せ先行脚消耗リスク")
            risks.append(TacticalRunnerRisk(horse_number=g.horse_number, horse_name=g.horse_name, risk_tags=tags))
    scored.sort(key=lambda pair: (-pair[0], pair[1].horse_number))
    return [item for _, item in scored[:5]], risks[:5]


def _build_branches(
    geometry: Sequence[RunnerTacticalGeometry],
    *,
    is_turf_start_dirt: bool,
    course_baseline_rpci: float | None,
    pace_pressure_index: float | None,
    lead_uncertainty_index: float | None,
) -> list[TacticalBranch]:
    by_lead = sorted(geometry, key=lambda g: (-g.early_lead_probability, g.horse_number))
    by_top3 = sorted(geometry, key=lambda g: (-g.early_top3_probability, g.horse_number))
    top_leader = by_lead[0]
    second_leader = by_lead[1] if len(by_lead) > 1 else top_leader
    high_pressure_default = (
        (pace_pressure_index is not None and pace_pressure_index >= 0.25)
        or (
            course_baseline_rpci is not None
            and course_baseline_rpci < 47.5
            and len(by_top3) >= 2
            and by_top3[1].early_top3_probability >= 0.45
        )
        or any("pinched_rail_leader" in g.tactical_tags for g in geometry)
    )

    control_favored, control_risks = _rank_forward_control_favored(geometry)
    control_triggers = [
        f"最有力逃げ候補 #{top_leader.horse_number}（先頭確率 {top_leader.early_lead_probability:.2f}）が序盤で主導権を単独掌握",
        "2番手以下が無理に競り掛けず隊列が早期に縦長・折り合い重視で安定",
    ]
    if is_turf_start_dirt:
        outer_turf = [g for g in geometry if "turf_start_outer_advantage" in g.tactical_tags]
        if outer_turf:
            control_triggers.append(
                f"芝スタート外枠先行候補 #{outer_turf[0].horse_number} がスムーズに2列目外へ合流しペースを乱さない"
            )
    lone_branch = TacticalBranch(
        branch_id="lone_lead_control",
        branch_role="counter_structural_hypothesis" if high_pressure_default else "primary_structural_hypothesis",
        title=f"#{top_leader.horse_number} 先手掌握・息の入る前残り枝",
        anchor_horse_numbers=[top_leader.horse_number],
        trigger_conditions=control_triggers,
        position_model_support={
            "anchor_early_lead_probability": top_leader.early_lead_probability,
            "second_early_lead_probability": second_leader.early_lead_probability,
            "pace_pressure_index": pace_pressure_index if pace_pressure_index is not None else 0.0,
        },
        projected_lap_regime="closing_sprint" if (course_baseline_rpci or 50.0) >= 49.0 else "balanced_pace",
        expected_rpci_direction="higher_than_course_baseline",
        fourth_corner_tactical_dynamics="先頭・好位勢が余力を残したまま3〜4角を回り、直線も脚色が鈍らず後方一気が届きにくい隊列。",
        favored_runners=control_favored,
        vulnerable_runners=control_risks,
    )

    duel_anchors = [g.horse_number for g in by_top3[:2]]
    duel_favored, duel_risks = _rank_sustained_pressure_favored(geometry)
    if len(duel_anchors) >= 2:
        duel_triggers = [
            f"先行意欲上位 #{duel_anchors[0]} と #{duel_anchors[1]}（前3頭率 {by_top3[0].early_top3_probability:.2f} / {by_top3[1].early_top3_probability:.2f}）が主張を譲らず前半からペースアップ",
        ]
    else:
        duel_triggers = [
            f"先手候補 #{duel_anchors[0]}（前3頭率 {by_top3[0].early_top3_probability:.2f}）に対して外・後続が早めにプレッシャーを掛けてペースアップ",
        ]
    pinched = [g for g in geometry if "pinched_rail_leader" in g.tactical_tags]
    if pinched:
        duel_triggers.append(
            f"内枠先手候補 #{pinched[0].horse_number} が外枠先行馬 {pinched[0].outside_faster_early_count} 頭に被されないよう序盤から押して主張"
        )
    if is_turf_start_dirt:
        duel_triggers.append("芝スタート区間で外枠勢が勢いに乗って内枠勢を被せに行き、1〜2角進入がタイト化")
    duel_branch = TacticalBranch(
        branch_id="contested_front_duel",
        branch_role="primary_structural_hypothesis" if high_pressure_default else "counter_structural_hypothesis",
        title="先行勢競り合い・持続消耗差し台頭枝",
        anchor_horse_numbers=duel_anchors,
        trigger_conditions=duel_triggers,
        position_model_support={
            "top_front_early_top3_sum": round(sum(g.early_top3_probability for g in by_top3[:3]), 4),
            "pace_pressure_index": pace_pressure_index if pace_pressure_index is not None else 0.0,
        },
        projected_lap_regime="sustained_pace",
        expected_rpci_direction="lower_than_course_baseline",
        fourth_corner_tactical_dynamics="3角手前から先行勢の脚色が厳しくなり、中団外〜差し・持続型および距離短縮ショック馬が4角外目から一気に浮上。",
        favored_runners=duel_favored,
        vulnerable_runners=duel_risks,
    )

    branches = [duel_branch, lone_branch] if high_pressure_default else [lone_branch, duel_branch]

    if (lead_uncertainty_index or 0.0) >= 0.78:
        aggressive_mid = sorted(
            geometry,
            key=lambda g: (
                -(g.early_top3_probability - g.early_lead_probability),
                -g.sustained_regime_top3,
                g.horse_number,
            ),
        )[:2]
        shift_anchors = [g.horse_number for g in aggressive_mid]
        shift_favored = [
            _to_match(
                g,
                [
                    "確たる逃げ馬不在の低圧戦で積極騎乗なら楽な番手・ハナ奪取が可能",
                    f"序盤期待順位 {g.early_expected_rank:.1f}",
                ],
                "closing_sprint",
            )
            for g in by_top3[:4]
        ]
        shift_risks = [
            TacticalRunnerRisk(
                horse_number=g.horse_number,
                horse_name=g.horse_name,
                risk_tags=["unplanned_slow_sprint_risk", "けん制スローで後方のまま上がりが間に合わない懸念"],
            )
            for g in sorted(geometry, key=lambda item: (-item.early_expected_rank, item.horse_number))[:3]
        ]
        branches.append(
            TacticalBranch(
                branch_id="leaderless_tactical_shift",
                branch_role="tail_volatility_hypothesis",
                title="明確な逃げ不在・奇襲先行＆けん制スロー分岐",
                anchor_horse_numbers=shift_anchors,
                trigger_conditions=[
                    f"先頭不確実性指数 {lead_uncertainty_index:.3f} と高く絶対的ハナ主張馬が不在",
                    "スタートを決めた好位馬または積極騎手が予期せずハナ・2番手へ収まり隊列が入れ替わる",
                ],
                position_model_support={"lead_uncertainty_index": float(lead_uncertainty_index or 0.0)},
                projected_lap_regime="closing_sprint",
                expected_rpci_direction="higher_than_course_baseline",
                fourth_corner_tactical_dynamics="道中緩みからの3角〜4角瞬発力勝負となり、予想外に前へ付けた馬が残る一方、後方決め打ち勢が差し損ねる。",
                favored_runners=shift_favored,
                vulnerable_runners=shift_risks,
            )
        )

    makuri_runners = [g for g in geometry if "makuri_capable" in g.tactical_tags]
    if makuri_runners:
        makuri_favored = [
            _to_match(
                g,
                [
                    "道中順位押上げ（マクリ・捲り進出）実績あり",
                    f"基準1C {g.early_expected_rank:.1f} → 4C {g.fourth_expected_rank:.1f}",
                ],
                "balanced_pace",
            )
            for g in makuri_runners[:4]
        ]
        branches.append(
            TacticalBranch(
                branch_id="outer_sweep_or_makuri",
                branch_role="tail_volatility_hypothesis",
                title="向正面〜3角マクリ介入による隊列崩壊分岐",
                anchor_horse_numbers=[g.horse_number for g in makuri_runners[:3]],
                trigger_conditions=[
                    f"道中押上げ実績を持つ #{', #'.join(str(g.horse_number) for g in makuri_runners[:3])} が中盤の緩みに乗じて外から早めに進出",
                ],
                position_model_support={"makuri_candidate_count": float(len(makuri_runners))},
                projected_lap_regime="sustained_pace" if (course_baseline_rpci or 50.0) < 50.0 else "balanced_pace",
                expected_rpci_direction="lower_than_course_baseline",
                fourth_corner_tactical_dynamics="3〜4角でマクリ馬と先頭勢が早めに並び掛け、ロングスパート戦となってイン差し馬・バテない差し馬が連動浮上。",
                favored_runners=makuri_favored,
                vulnerable_runners=[
                    TacticalRunnerRisk(
                        horse_number=g.horse_number,
                        horse_name=g.horse_name,
                        risk_tags=["mid_race_pressure_squeeze", "早仕掛けを受けて余力不足で直線失速するリスク"],
                    )
                    for g in by_lead[:2]
                ],
            )
        )
    return branches[:4]


def _build_counterfactual_questions(
    geometry: Sequence[RunnerTacticalGeometry],
    branches: Sequence[TacticalBranch],
    *,
    is_turf_start_dirt: bool,
    course_baseline_rpci: float | None,
    lead_uncertainty_index: float | None,
) -> list[str]:
    questions: list[str] = []
    primary = branches[0]
    counter = branches[1] if len(branches) > 1 else branches[0]
    questions.append(
        f"本線「{primary.title}」に対して、対抗枝「{counter.title}」が現実化するトリガー（騎手意識・発馬・隣枠の被せ）はオッズ上過小評価されていないか？"
    )
    pinched = [g for g in geometry if "pinched_rail_leader" in g.tactical_tags]
    if pinched:
        questions.append(
            f"内枠先行の #{pinched[0].horse_number}（外に速い馬{pinched[0].outside_faster_early_count}頭）が砂被り・包まれリスクを避けるため無理押ししてハイペース消耗に陥らないか？"
        )
    kickback = [g for g in geometry if "dirt_switch_inner_kickback_risk" in g.tactical_tags]
    if kickback:
        questions.append(
            f"ダート替わり内枠の #{', #'.join(str(g.horse_number) for g in kickback)} は初ダートの砂被り減速を血統や先行力で克服できる根拠があるか？"
        )
    if is_turf_start_dirt:
        questions.append("芝スタート外枠勢の助走加速で内枠馬が1角までにポジションを下げ過ぎないか？")
    if (lead_uncertainty_index or 0.0) >= 0.85:
        questions.append(
            f"先頭不確実性指数が {lead_uncertainty_index:.3f} と高く、過去脚質だけで逃げ・スローを決め打ちする前提崩壊リスクはないか？"
        )
    if course_baseline_rpci is not None and course_baseline_rpci >= 52.0:
        questions.append(
            f"コース平均RPCI {course_baseline_rpci:.2f} の瞬発戦前提でも、重・不良馬場や先行勢増で持久戦（RPCI<48）へ反転する可能性はないか？"
        )
    return questions[:4]


def synthesize_tactical_scenario_tree(
    horses: Sequence[HorsePositionScenario],
    scenarios: Sequence[Any],
    lead_uncertainty_index: float | None,
    context: Mapping[str, Any],
) -> TacticalScenarioTree:
    """馬別位置シナリオと枠順・距離替わり・過去PCI/RPCI履歴から戦術分岐ツリーを構築する。"""

    if not horses:
        return TacticalScenarioTree()
    ordered = sorted(horses, key=lambda item: item.horse_number)
    by_lead = sorted(ordered, key=lambda item: (-item.early_lead_probability, item.horse_number))
    top_leader = by_lead[0].horse_number
    second_lead_prob = by_lead[1].early_lead_probability if len(by_lead) > 1 else 0.0
    surface = str(context.get("surface") or "") or None
    is_turf_start_dirt = bool(context.get("is_turf_start_dirt", False))
    runner_map: Mapping[int, Mapping[str, Any]] = context.get("runners", {})  # type: ignore[assignment]
    field_size = len(ordered)

    geometry: list[RunnerTacticalGeometry] = []
    for horse in ordered:
        inside_faster, outside_faster = _neighbor_counts(horse, ordered)
        r_ctx = runner_map.get(horse.horse_number, {})
        tags = _runner_tactical_tags(
            horse,
            field_size=field_size,
            surface=surface,
            is_turf_start_dirt=is_turf_start_dirt,
            inside_faster=inside_faster,
            outside_faster=outside_faster,
            runner_ctx=r_ctx,
            top_leader_number=top_leader,
            second_lead_probability=second_lead_prob,
        )
        geometry.append(
            RunnerTacticalGeometry(
                horse_number=horse.horse_number,
                horse_name=horse.horse_name,
                frame_number=r_ctx.get("frame_number"),
                early_expected_rank=horse.early_expected_rank,
                early_lead_probability=horse.early_lead_probability,
                early_top3_probability=horse.early_top3_probability,
                fourth_expected_rank=horse.fourth_expected_rank,
                inside_faster_early_count=inside_faster,
                outside_faster_early_count=outside_faster,
                distance_delta_meters=r_ctx.get("distance_delta_meters"),
                surface_switched=r_ctx.get("surface_switched"),
                historical_mean_pci=r_ctx.get("historical_mean_pci"),
                sustained_regime_starts=int(r_ctx.get("sustained_regime_starts", 0)),
                sustained_regime_top3=int(r_ctx.get("sustained_regime_top3", 0)),
                balanced_regime_starts=int(r_ctx.get("balanced_regime_starts", 0)),
                balanced_regime_top3=int(r_ctx.get("balanced_regime_top3", 0)),
                sprint_regime_starts=int(r_ctx.get("sprint_regime_starts", 0)),
                sprint_regime_top3=int(r_ctx.get("sprint_regime_top3", 0)),
                tactical_tags=tags,
            )
        )

    pace_index = _extract_pace_pressure_index(scenarios)
    baseline_rpci = context.get("course_baseline_rpci")
    branches = _build_branches(
        geometry,
        is_turf_start_dirt=is_turf_start_dirt,
        course_baseline_rpci=baseline_rpci,
        pace_pressure_index=pace_index,
        lead_uncertainty_index=lead_uncertainty_index,
    )
    questions = _build_counterfactual_questions(
        geometry,
        branches,
        is_turf_start_dirt=is_turf_start_dirt,
        course_baseline_rpci=baseline_rpci,
        lead_uncertainty_index=lead_uncertainty_index,
    )
    return TacticalScenarioTree(
        course_baseline_rpci=baseline_rpci,
        course_baseline_lap_regime=context.get("course_baseline_lap_regime"),
        is_turf_start_dirt=is_turf_start_dirt,
        pace_pressure_index=pace_index,
        lead_uncertainty_index=lead_uncertainty_index,
        gate_geometry=geometry,
        branches=branches,
        counterfactual_audit_questions=questions,
    )
