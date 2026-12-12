"""競馬場・距離・走路条件の枠順・脚質・4角位置・馬場別優位性を集計するMCPツール。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Callable

from pydantic import BaseModel, ConfigDict, Field

from jvdata_bridge_mcp.database import JvDataDatabase
from jvdata_bridge_mcp.tools._people import venue_code as resolve_venue_code
from jvdata_bridge_mcp.tools._race_boundary import RaceBoundary, RaceCode, before_boundary_sql, resolve_race_boundary
from jvdata_bridge_mcp.tools._runtime import fetch_rows
from jvdata_bridge_mcp.tools._text import clean_whitespace, surface_from_track
from jvdata_bridge_mcp.tools.pace._normalization import normalized_running_style_sql
from jvdata_bridge_mcp.tools.race.condition_changes import track_components

RacecourseCode = Annotated[str, Field(description="競馬場コード（01..10）または競馬場名。race_code指定時は省略可")]
Distance = Annotated[int, Field(description="距離（m）。race_code指定時は省略可")]
TrackCode = Annotated[str, Field(description="走路コード。空文字またはrace_code指定時は自動・全走路")]
LookbackDays = Annotated[int, Field(ge=0, le=36500, description="遡及日数。0は全期間、既定1825（約5年）")]


class CourseMetadata(BaseModel):
    """対象コースの基本情報と集計範囲。"""

    model_config = ConfigDict(extra="forbid")

    racecourse_code: str = Field(description="競馬場コード")
    racecourse_name: str | None = Field(default=None, description="競馬場名")
    distance_meters: int = Field(description="距離。m")
    track_code: str | None = Field(default=None, description="走路コード")
    track_name: str | None = Field(default=None, description="走路名")
    surface: str = Field(description="走路材質（turf/dirt/jump/unknown）")
    course_direction: str | None = Field(default=None, description="回り方向（left/right/straight）")
    course_layout: str | None = Field(default=None, description="内外回り")
    race_count: int = Field(default=0, description="集計対象レース数")
    starts: int = Field(default=0, description="集計対象延べ出走数")
    evidence_start_date: str | None = Field(default=None, description="集計開始日")
    evidence_end_date: str | None = Field(default=None, description="集計終了日")


class AdvantageBucket(BaseModel):
    """枠・脚質・4角通過順位ゾーン別の集計1件。"""

    model_config = ConfigDict(extra="forbid")

    key: str = Field(description="区分キー")
    label: str = Field(description="表示名")
    starts: int = Field(description="出走数")
    wins: int = Field(description="勝利数")
    top3_finishes: int = Field(description="3着以内数")
    win_rate: float | None = Field(default=None, description="勝率（0〜1）")
    top3_rate: float | None = Field(default=None, description="複勝率（0〜1）")
    average_finish_position: float | None = Field(default=None, description="平均着順")
    average_win_odds: float | None = Field(default=None, description="平均単勝オッズ")


class GroundStyleSummary(BaseModel):
    """良馬場・道悪別の先行/差しおよび内枠/外枠傾向比較。"""

    model_config = ConfigDict(extra="forbid")

    race_count: int = Field(default=0, description="レース数")
    starts: int = Field(default=0, description="出走数")
    forward_top3_rate: float | None = Field(default=None, description="逃げ・先行馬の複勝率（0〜1）")
    closer_top3_rate: float | None = Field(default=None, description="差し・追込馬の複勝率（0〜1）")
    inner_frame_top3_rate: float | None = Field(default=None, description="内枠（1〜2枠）の複勝率（0〜1）")
    outer_frame_top3_rate: float | None = Field(default=None, description="外枠（7〜8枠）の複勝率（0〜1）")


class CourseAdvantageAnalyzerOutput(BaseModel):
    """競馬場・距離・走路条件のコースバイアス分析。"""

    result_policy: str = "complete_official_or_provisional; provisional_can_be_revised"
    race_code: str | None = Field(default=None, description="基準レースコード")
    lookback_days: int = Field(description="集計遡及日数（0は全期間）")
    course: CourseMetadata | None = Field(default=None, description="対象コース基本情報")
    by_frame_zone: list[AdvantageBucket] = Field(default_factory=list, description="枠ゾーン別成績（内/中/外）")
    by_frame: list[AdvantageBucket] = Field(default_factory=list, description="枠番別成績（1〜8枠）")
    by_running_style: list[AdvantageBucket] = Field(default_factory=list, description="脚質別成績")
    by_fourth_corner_zone: list[AdvantageBucket] = Field(default_factory=list, description="4角位置ゾーン別成績")
    ground_comparison: dict[str, GroundStyleSummary] = Field(
        default_factory=dict, description="良馬場(dry)と道悪(wet)の比較"
    )
    boundary: RaceBoundary | None = None


_TARGET_SQL = """
SELECT venue_code, venue_name, distance_meters, track_code, track_name
FROM jv_data.races
WHERE race_id = :race_code
LIMIT 1
"""

_STYLE_EXPR = normalized_running_style_sql("rr.running_style_code")

_SQL = f"""
WITH base_races AS MATERIALIZED (
    SELECT
        r.race_id,
        r.race_date,
        r.venue_code,
        r.venue_name,
        r.distance_meters,
        r.track_code,
        r.track_name,
        CASE
            WHEN CASE WHEN r.track_name LIKE '%芝%' THEN r.turf_condition_name ELSE r.dirt_condition_name END
                IN ('稍重', '重', '不良') THEN 'wet'
            ELSE 'dry'
        END AS ground_group
    FROM jv_data.races AS r
    WHERE r.venue_code = :racecourse_code
      AND r.distance_meters = :distance
      AND (:track_code = '' OR r.track_code = :track_code)
      AND (:lookback_days = 0 OR r.race_date >= CAST(:cutoff_ref_date AS date) - (:lookback_days * INTERVAL '1 day'))
      AND r.is_complete_result IS TRUE
      AND COALESCE(r.starters, 0) > 0
      AND {before_boundary_sql("r")}
), runner_rows AS MATERIALIZED (
    SELECT
        br.race_id,
        br.race_date,
        br.venue_name,
        br.track_code,
        br.track_name,
        br.ground_group,
        c.frame_number,
        rr.finish_position,
        rr.final_win_odds,
        rr.corner_4_position,
        {_STYLE_EXPR} AS running_style
    FROM base_races AS br
    JOIN jv_mart.race_cards AS c ON c.race_id = br.race_id
    JOIN jv_mart.race_results AS rr
      ON rr.race_id = br.race_id
     AND rr.horse_number = c.horse_number
     AND rr.horse_id = c.horse_id
    WHERE c.race_id = ANY(ARRAY(SELECT race_id FROM base_races))
      AND rr.race_id = ANY(ARRAY(SELECT race_id FROM base_races))
      AND rr.is_complete_result IS TRUE
      AND rr.is_starter IS TRUE
      AND rr.result_status_code IN ('official', 'provisional_complete')
), meta AS (
    SELECT
        'meta'::text AS section,
        'meta'::text AS bucket_key,
        MAX(venue_name) AS venue_name,
        MAX(track_name) AS track_name,
        COUNT(DISTINCT race_id)::bigint AS race_count,
        COUNT(*)::bigint AS starts,
        0::bigint AS wins,
        0::bigint AS top3_finishes,
        MIN(race_date)::text AS min_date,
        MAX(race_date)::text AS max_date,
        NULL::double precision AS avg_finish,
        NULL::double precision AS avg_odds,
        0::bigint AS extra_a,
        0::bigint AS extra_b,
        0::bigint AS extra_c,
        0::bigint AS extra_d
    FROM runner_rows
), frame_zone AS (
    SELECT
        'frame_zone'::text AS section,
        CASE
            WHEN frame_number BETWEEN 1 AND 2 THEN 'inner_1_2'
            WHEN frame_number BETWEEN 3 AND 6 THEN 'middle_3_6'
            ELSE 'outer_7_8'
        END AS bucket_key,
        NULL::text, NULL::text,
        0::bigint,
        COUNT(*)::bigint,
        COUNT(*) FILTER (WHERE finish_position = 1)::bigint,
        COUNT(*) FILTER (WHERE finish_position <= 3)::bigint,
        NULL::text, NULL::text,
        AVG(finish_position)::double precision,
        AVG(final_win_odds)::double precision,
        0::bigint, 0::bigint, 0::bigint, 0::bigint
    FROM runner_rows
    WHERE frame_number BETWEEN 1 AND 8
    GROUP BY 2
), frame_single AS (
    SELECT
        'frame'::text AS section,
        'frame_' || frame_number::text AS bucket_key,
        NULL::text, NULL::text,
        0::bigint,
        COUNT(*)::bigint,
        COUNT(*) FILTER (WHERE finish_position = 1)::bigint,
        COUNT(*) FILTER (WHERE finish_position <= 3)::bigint,
        NULL::text, NULL::text,
        AVG(finish_position)::double precision,
        AVG(final_win_odds)::double precision,
        0::bigint, 0::bigint, 0::bigint, 0::bigint
    FROM runner_rows
    WHERE frame_number BETWEEN 1 AND 8
    GROUP BY 2
), style_rows AS (
    SELECT
        'style'::text AS section,
        running_style AS bucket_key,
        NULL::text, NULL::text,
        0::bigint,
        COUNT(*)::bigint,
        COUNT(*) FILTER (WHERE finish_position = 1)::bigint,
        COUNT(*) FILTER (WHERE finish_position <= 3)::bigint,
        NULL::text, NULL::text,
        AVG(finish_position)::double precision,
        AVG(final_win_odds)::double precision,
        0::bigint, 0::bigint, 0::bigint, 0::bigint
    FROM runner_rows
    WHERE running_style <> 'unknown'
    GROUP BY 2
), corner4_rows AS (
    SELECT
        'corner4'::text AS section,
        CASE
            WHEN corner_4_position <= 2 THEN 'lead_1_2'
            WHEN corner_4_position <= 5 THEN 'forward_3_5'
            WHEN corner_4_position <= 9 THEN 'mid_6_9'
            ELSE 'rear_10_plus'
        END AS bucket_key,
        NULL::text, NULL::text,
        0::bigint,
        COUNT(*)::bigint,
        COUNT(*) FILTER (WHERE finish_position = 1)::bigint,
        COUNT(*) FILTER (WHERE finish_position <= 3)::bigint,
        NULL::text, NULL::text,
        AVG(finish_position)::double precision,
        AVG(final_win_odds)::double precision,
        0::bigint, 0::bigint, 0::bigint, 0::bigint
    FROM runner_rows
    WHERE corner_4_position IS NOT NULL AND corner_4_position >= 1
    GROUP BY 2
), ground_rows AS (
    SELECT
        'ground'::text AS section,
        ground_group AS bucket_key,
        NULL::text, NULL::text,
        COUNT(DISTINCT race_id)::bigint,
        COUNT(*)::bigint,
        COUNT(*) FILTER (WHERE running_style IN ('front_runner', 'stalker'))::bigint AS wins,
        COUNT(*) FILTER (WHERE running_style IN ('front_runner', 'stalker') AND finish_position <= 3)::bigint
            AS top3_finishes,
        NULL::text, NULL::text,
        NULL::double precision,
        NULL::double precision,
        COUNT(*) FILTER (WHERE running_style IN ('closer', 'deep_closer'))::bigint AS extra_a,
        COUNT(*) FILTER (WHERE running_style IN ('closer', 'deep_closer') AND finish_position <= 3)::bigint
            AS extra_b,
        COUNT(*) FILTER (WHERE frame_number BETWEEN 1 AND 2)::bigint AS extra_c,
        COUNT(*) FILTER (WHERE frame_number BETWEEN 1 AND 2 AND finish_position <= 3)::bigint AS extra_d
    FROM runner_rows
    GROUP BY 2
), ground_frames AS (
    SELECT
        'ground_outer'::text AS section,
        ground_group AS bucket_key,
        NULL::text, NULL::text,
        0::bigint,
        COUNT(*) FILTER (WHERE frame_number BETWEEN 7 AND 8)::bigint,
        COUNT(*) FILTER (WHERE frame_number BETWEEN 7 AND 8 AND finish_position <= 3)::bigint,
        0::bigint,
        NULL::text, NULL::text,
        NULL::double precision,
        NULL::double precision,
        0::bigint, 0::bigint, 0::bigint, 0::bigint
    FROM runner_rows
    GROUP BY 2
)
SELECT * FROM meta
UNION ALL SELECT * FROM frame_zone
UNION ALL SELECT * FROM frame_single
UNION ALL SELECT * FROM style_rows
UNION ALL SELECT * FROM corner4_rows
UNION ALL SELECT * FROM ground_rows
UNION ALL SELECT * FROM ground_frames
"""

_FRAME_ZONE_LABELS = {
    "inner_1_2": ("内枠 (1-2枠)", 1),
    "middle_3_6": ("中枠 (3-6枠)", 2),
    "outer_7_8": ("外枠 (7-8枠)", 3),
}
_STYLE_LABELS = {
    "front_runner": ("逃げ", 1),
    "stalker": ("先行", 2),
    "closer": ("差し", 3),
    "deep_closer": ("追込", 4),
}
_CORNER4_LABELS = {
    "lead_1_2": ("4角1-2番手", 1),
    "forward_3_5": ("4角3-5番手", 2),
    "mid_6_9": ("4角6-9番手", 3),
    "rear_10_plus": ("4角10番手以下", 4),
}


def _rate(wins: int, starts: int) -> float | None:
    return round(wins / starts, 4) if starts > 0 else None


def _bucket(row: Mapping[str, object], label: str) -> AdvantageBucket:
    starts = int(row.get("starts") or 0)
    wins = int(row.get("wins") or 0)
    top3 = int(row.get("top3_finishes") or 0)
    avg_finish = row.get("avg_finish")
    avg_odds = row.get("avg_odds")
    return AdvantageBucket(
        key=str(row["bucket_key"]),
        label=label,
        starts=starts,
        wins=wins,
        top3_finishes=top3,
        win_rate=_rate(wins, starts),
        top3_rate=_rate(top3, starts),
        average_finish_position=round(float(avg_finish), 3) if avg_finish is not None else None,
        average_win_odds=round(float(avg_odds), 2) if avg_odds is not None else None,
    )


def build_course_advantage_analyzer_tool(database: JvDataDatabase) -> Callable[..., object]:
    """共有read-only DBを注入したcourse_advantage_analyzer関数を作る。"""

    async def course_advantage_analyzer(
        racecourse_code: RacecourseCode = "",
        distance: Distance = 0,
        race_code: RaceCode = "",
        track_code: TrackCode = "",
        lookback_days: LookbackDays = 1825,
    ) -> CourseAdvantageAnalyzerOutput:
        """競馬場・距離・走路別の枠順・脚質・4角位置・馬場別優位性を分析する。

        race_codeを指定すると競馬場・距離・走路を自動解決する。対象レース以前の完了実績から
        枠ゾーン別（内/中/外）、枠番別、脚質別、4角順位ゾーン別、良/道悪別の勝率・複勝率を集計する。

        Args:
            racecourse_code: 競馬場コードまたは競馬場名（race_code指定時は省略可）。
            distance: 距離（m）（race_code指定時は省略可）。
            race_code: 基準レースコード。発走前境界の基準にも使う。
            track_code: 走路コード。空文字は全走路（race_code指定時は自動取得）。
            lookback_days: 集計する遡及日数。0は全期間、既定1825日。

        Returns:
            コース別の詳細バイアス集計。
        """

        if lookback_days < 0:
            raise ValueError("lookback_days must be nonnegative")

        resolved_venue = resolve_venue_code(racecourse_code) if racecourse_code.strip() else ""
        resolved_distance = int(distance)
        resolved_track = track_code.strip()
        target_track_name: str | None = None

        if race_code:
            targets = await fetch_rows(database, _TARGET_SQL, {"race_code": race_code}, disable_jit=True)
            if not targets and (not resolved_venue or resolved_distance <= 0):
                raise ValueError(f"target race was not found: {race_code}")
            if targets:
                t = targets[0]
                if not resolved_venue:
                    resolved_venue = str(t.get("venue_code") or "")
                if resolved_distance <= 0 and t.get("distance_meters") is not None:
                    resolved_distance = int(t["distance_meters"])
                if not resolved_track and t.get("track_code"):
                    resolved_track = str(t["track_code"])
                target_track_name = clean_whitespace(t.get("track_name"))

        if not resolved_venue or resolved_distance <= 0:
            raise ValueError("race_code or both racecourse_code and positive distance are required")

        boundary = await resolve_race_boundary(database, race_code)
        cutoff_ref = boundary.race_date or boundary.analysis_at[:10]
        rows = await fetch_rows(
            database,
            _SQL,
            {
                "racecourse_code": resolved_venue,
                "distance": resolved_distance,
                "track_code": resolved_track,
                "lookback_days": lookback_days,
                "cutoff_ref_date": cutoff_ref,
                **boundary.parameters(),
            },
            disable_jit=True,
        )

        meta_row = next((r for r in rows if r.get("section") == "meta"), None)
        track_name = clean_whitespace(meta_row.get("track_name") if meta_row else None) or target_track_name
        parts = track_components(track_name)
        course_meta = CourseMetadata(
            racecourse_code=resolved_venue,
            racecourse_name=clean_whitespace(meta_row.get("venue_name")) if meta_row else None,
            distance_meters=resolved_distance,
            track_code=resolved_track or None,
            track_name=track_name,
            surface=surface_from_track(resolved_track, track_name),
            course_direction=parts["direction"],
            course_layout=parts["layout"],
            race_count=int(meta_row["race_count"]) if meta_row else 0,
            starts=int(meta_row["starts"]) if meta_row else 0,
            evidence_start_date=str(meta_row["min_date"]) if meta_row and meta_row.get("min_date") else None,
            evidence_end_date=str(meta_row["max_date"]) if meta_row and meta_row.get("max_date") else None,
        )

        by_frame_zone = sorted(
            [
                _bucket(r, _FRAME_ZONE_LABELS[str(r["bucket_key"])][0])
                for r in rows
                if r.get("section") == "frame_zone"
            ],
            key=lambda b: _FRAME_ZONE_LABELS[b.key][1],
        )
        by_frame = sorted(
            [
                _bucket(r, f"{str(r['bucket_key']).removeprefix('frame_')}枠")
                for r in rows
                if r.get("section") == "frame"
            ],
            key=lambda b: int(b.key.removeprefix("frame_")),
        )
        by_running_style = sorted(
            [
                _bucket(r, _STYLE_LABELS.get(str(r["bucket_key"]), (str(r["bucket_key"]), 99))[0])
                for r in rows
                if r.get("section") == "style"
            ],
            key=lambda b: _STYLE_LABELS.get(b.key, ("", 99))[1],
        )
        by_fourth_corner_zone = sorted(
            [_bucket(r, _CORNER4_LABELS[str(r["bucket_key"])][0]) for r in rows if r.get("section") == "corner4"],
            key=lambda b: _CORNER4_LABELS[b.key][1],
        )

        outer_map = {str(r["bucket_key"]): r for r in rows if r.get("section") == "ground_outer"}
        ground_comparison: dict[str, GroundStyleSummary] = {}
        for r in rows:
            if r.get("section") != "ground":
                continue
            gkey = str(r["bucket_key"])
            outer = outer_map.get(gkey, {})
            fwd_starts = int(r.get("wins") or 0)
            fwd_top3 = int(r.get("top3_finishes") or 0)
            cls_starts = int(r.get("extra_a") or 0)
            cls_top3 = int(r.get("extra_b") or 0)
            in_starts = int(r.get("extra_c") or 0)
            in_top3 = int(r.get("extra_d") or 0)
            out_starts = int(outer.get("starts") or 0)
            out_top3 = int(outer.get("wins") or 0)
            ground_comparison[gkey] = GroundStyleSummary(
                race_count=int(r.get("race_count") or 0),
                starts=int(r.get("starts") or 0),
                forward_top3_rate=_rate(fwd_top3, fwd_starts),
                closer_top3_rate=_rate(cls_top3, cls_starts),
                inner_frame_top3_rate=_rate(in_top3, in_starts),
                outer_frame_top3_rate=_rate(out_top3, out_starts),
            )

        return CourseAdvantageAnalyzerOutput(
            race_code=race_code or None,
            lookback_days=lookback_days,
            course=course_meta,
            by_frame_zone=by_frame_zone,
            by_frame=by_frame,
            by_running_style=by_running_style,
            by_fourth_corner_zone=by_fourth_corner_zone,
            ground_comparison=ground_comparison,
            boundary=boundary,
        )

    return course_advantage_analyzer
