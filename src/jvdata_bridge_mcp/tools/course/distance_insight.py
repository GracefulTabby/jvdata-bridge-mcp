"""競馬場・距離・走路条件のペース構造、馬場別基準タイム、コースレコードを分析するMCPツール。"""

from __future__ import annotations

from typing import Annotated, Callable

from pydantic import BaseModel, ConfigDict, Field

from jvdata_bridge_mcp.database import JvDataDatabase
from jvdata_bridge_mcp.tools._people import venue_code as resolve_venue_code
from jvdata_bridge_mcp.tools._race_boundary import RaceBoundary, RaceCode, before_boundary_sql, resolve_race_boundary
from jvdata_bridge_mcp.tools._runtime import fetch_rows
from jvdata_bridge_mcp.tools._text import clean_whitespace, surface_from_track
from jvdata_bridge_mcp.tools.race._laps import classify_lap_regime

RacecourseCode = Annotated[str, Field(description="競馬場コード（01..10）または競馬場名。race_code指定時は省略可")]
Distance = Annotated[int, Field(description="距離（m）。race_code指定時は省略可")]
TrackCode = Annotated[str, Field(description="走路コード。空文字またはrace_code指定時は自動・全走路")]
LookbackDays = Annotated[int, Field(ge=0, le=36500, description="遡及日数。0は全期間、既定1825（約5年）")]


class CourseInsightSummary(BaseModel):
    """対象コースの距離別基本統計。"""

    model_config = ConfigDict(extra="forbid")

    racecourse_code: str = Field(description="競馬場コード")
    racecourse_name: str | None = Field(default=None, description="競馬場名")
    distance_meters: int = Field(description="距離。m")
    track_code: str | None = Field(default=None, description="走路コード")
    track_name: str | None = Field(default=None, description="走路名")
    surface: str = Field(description="走路材質")
    race_count: int = Field(default=0, description="対象レース数")
    evidence_start_date: str | None = None
    evidence_end_date: str | None = None
    average_first_three_furlongs: float | None = Field(default=None, description="平均前半3ハロン。秒")
    average_last_three_furlongs: float | None = Field(default=None, description="平均上がり3ハロン。秒")
    average_rpci: float | None = Field(
        default=None, description="平均RPCI（52超=瞬発力戦傾向、48未満=持続消耗戦傾向）"
    )
    course_lap_character: str | None = Field(
        default=None, description="平均RPCIに基づくコースラップ特性（sustained_pace / balanced_pace / closing_sprint）"
    )
    average_starters: float | None = Field(default=None, description="平均出走頭数")


class PaceRegimeInsight(BaseModel):
    """ペース区分（ハイ・ミドル・スロー）別の出現割合と勝ち馬脚質傾向。"""

    model_config = ConfigDict(extra="forbid")

    regime: str = Field(description="ペース区分（high_pace / even_pace / slow_pace）")
    label: str = Field(description="日本語ラベル")
    race_count: int = Field(description="該当レース数")
    share: float | None = Field(default=None, description="構成比（0〜1）")
    avg_first_3f: float | None = Field(default=None, description="平均前半3F。秒")
    avg_last_3f: float | None = Field(default=None, description="平均上がり3F。秒")
    avg_rpci: float | None = Field(default=None, description="該当ペース区分での平均RPCI")
    avg_winner_last_3f: float | None = Field(default=None, description="勝ち馬平均上がり3F。秒")
    winner_forward_rate: float | None = Field(default=None, description="勝ち馬が逃げ・先行だった割合（0〜1）")
    winner_closer_rate: float | None = Field(default=None, description="勝ち馬が差し・追込だった割合（0〜1）")


class GroundTimeBenchmark(BaseModel):
    """馬場状態別の勝ちタイム基準統計。"""

    model_config = ConfigDict(extra="forbid")

    ground: str = Field(description="馬場状態（良/稍重/重/不良）")
    race_count: int = Field(description="対象レース数")
    avg_winning_time_seconds: float | None = Field(default=None, description="平均勝ちタイム。秒")
    median_winning_time_seconds: float | None = Field(default=None, description="中央値勝ちタイム。秒")
    fast_p25_winning_time_seconds: float | None = Field(default=None, description="上位25%好時計水準。秒")
    avg_winner_last_3f: float | None = Field(default=None, description="勝ち馬平均上がり3F。秒")


class CourseRecordEntry(BaseModel):
    """公式レコードマスターのコース・G1レコード情報。"""

    model_config = ConfigDict(extra="forbid")

    record_class: str | None = Field(default=None, description="コース/G1区分")
    record_type_name: str | None = Field(default=None, description="レコード区分名")
    record_time_seconds: float | None = Field(default=None, description="レコードタイム。秒")
    race_year: int | None = Field(default=None, description="樹立年")
    month_day: str | None = Field(default=None, description="樹立月日（MMDD）")
    race_name: str | None = Field(default=None, description="レース名")
    grade_name: str | None = Field(default=None, description="グレード名")
    ground: str | None = Field(default=None, description="馬場状態")
    holder_horse_name: str | None = Field(default=None, description="保持馬名")


class CourseDistanceInsightOutput(BaseModel):
    """競馬場・距離・走路別のペース傾向・基準タイム・コースレコード。"""

    result_policy: str = "complete_official_or_provisional; provisional_can_be_revised"
    race_code: str | None = Field(default=None, description="基準レースコード")
    lookback_days: int = Field(description="集計遡及日数（0は全期間）")
    course: CourseInsightSummary | None = Field(default=None, description="対象コース概要")
    pace_regimes: list[PaceRegimeInsight] = Field(default_factory=list, description="ペース区分別の発生率と勝ち馬傾向")
    benchmarks_by_ground: list[GroundTimeBenchmark] = Field(
        default_factory=list, description="馬場状態別の勝ちタイム・上がり基準"
    )
    course_records: list[CourseRecordEntry] = Field(default_factory=list, description="公式レコード一覧")
    boundary: RaceBoundary | None = None


_TARGET_SQL = """
SELECT venue_code, venue_name, distance_meters, track_code, track_name
FROM jv_data.races
WHERE race_id = :race_code
LIMIT 1
"""

_SQL = f"""
WITH scoped_races AS MATERIALIZED (
    SELECT
        r.race_id,
        r.race_date,
        r.venue_code,
        r.venue_name,
        r.distance_meters,
        r.track_code,
        r.track_name,
        r.starters,
        NULLIF(r.first_three_furlongs_seconds, 0) AS first_3f,
        NULLIF(r.last_three_furlongs_seconds, 0) AS last_3f,
        CASE WHEN r.track_name LIKE '%芝%' THEN r.turf_condition_name ELSE r.dirt_condition_name END AS ground,
        win.elapsed_seconds AS winning_time_seconds,
        win.last_three_furlongs_seconds AS winner_last_3f,
        win.running_style_code AS winner_style_code,
        CASE
            WHEN left(r.track_code, 1) IN ('1', '2')
             AND r.distance_meters > 600
             AND NULLIF(r.last_three_furlongs_seconds, 0) > 0
             AND win.elapsed_seconds > NULLIF(r.last_three_furlongs_seconds, 0)
            THEN (((win.elapsed_seconds - r.last_three_furlongs_seconds) * 600.0 / (r.distance_meters - 600))
                  / r.last_three_furlongs_seconds) * 100.0 - 50.0
        END AS rpci
    FROM jv_data.races AS r
    LEFT JOIN LATERAL (
        SELECT rr.elapsed_seconds, rr.last_three_furlongs_seconds, rr.running_style_code
        FROM jv_mart.race_results AS rr
        WHERE rr.race_id = r.race_id
          AND rr.finish_position = 1
          AND rr.is_complete_result IS TRUE
          AND rr.is_starter IS TRUE
          AND rr.result_status_code IN ('official', 'provisional_complete')
        ORDER BY rr.horse_number
        LIMIT 1
    ) AS win ON TRUE
    WHERE r.venue_code = :racecourse_code
      AND r.distance_meters = :distance
      AND (:track_code = '' OR r.track_code = :track_code)
      AND (:lookback_days = 0 OR r.race_date >= CAST(:cutoff_ref_date AS date) - (:lookback_days * INTERVAL '1 day'))
      AND r.is_complete_result IS TRUE
      AND COALESCE(r.starters, 0) > 0
      AND {before_boundary_sql("r")}
), summary AS (
    SELECT
        'summary'::text AS section,
        'summary'::text AS bucket_key,
        MAX(venue_name) AS venue_name,
        MAX(track_name) AS track_name,
        COUNT(*)::bigint AS race_count,
        MIN(race_date)::text AS min_date,
        MAX(race_date)::text AS max_date,
        AVG(first_3f)::double precision AS val_a,
        AVG(last_3f)::double precision AS val_b,
        AVG(starters)::double precision AS val_c,
        AVG(rpci)::double precision AS val_d,
        0::bigint AS count_a,
        0::bigint AS count_b,
        0::bigint AS count_c
    FROM scoped_races
), pace_rows AS (
    SELECT
        'pace'::text AS section,
        CASE
            WHEN first_3f - last_3f <= -1.0 THEN 'high_pace'
            WHEN first_3f - last_3f >= 1.0 THEN 'slow_pace'
            ELSE 'even_pace'
        END AS bucket_key,
        NULL::text, NULL::text,
        COUNT(*)::bigint AS race_count,
        NULL::text, NULL::text,
        AVG(first_3f)::double precision AS val_a,
        AVG(last_3f)::double precision AS val_b,
        AVG(winner_last_3f)::double precision AS val_c,
        AVG(rpci)::double precision AS val_d,
        COUNT(*) FILTER (WHERE winner_style_code IN ('1', '2'))::bigint AS count_a,
        COUNT(*) FILTER (WHERE winner_style_code IN ('3', '4'))::bigint AS count_b,
        COUNT(*) FILTER (WHERE winner_style_code IN ('1', '2', '3', '4'))::bigint AS count_c
    FROM scoped_races
    WHERE first_3f IS NOT NULL AND last_3f IS NOT NULL
    GROUP BY 2
), ground_rows AS (
    SELECT
        'ground'::text AS section,
        ground AS bucket_key,
        NULL::text, NULL::text,
        COUNT(*)::bigint AS race_count,
        NULL::text, NULL::text,
        AVG(winning_time_seconds)::double precision AS val_a,
        PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY winning_time_seconds)::double precision AS val_b,
        PERCENTILE_CONT(0.25) WITHIN GROUP (ORDER BY winning_time_seconds)::double precision AS val_c,
        AVG(winner_last_3f)::double precision AS val_d,
        0::bigint, 0::bigint, 0::bigint
    FROM scoped_races
    WHERE ground IS NOT NULL AND winning_time_seconds IS NOT NULL
    GROUP BY 2
)
SELECT * FROM summary
UNION ALL SELECT * FROM pace_rows
UNION ALL SELECT * FROM ground_rows
"""

_RECORD_SQL = """
SELECT
    rm.record_class,
    rm.record_type_name,
    rm.record_time_seconds,
    rm.race_year,
    rm.month_day,
    rm.race_name,
    rm.grade_name,
    CASE WHEN rm.track_name LIKE '%芝%' THEN rm.turf_condition_name ELSE rm.dirt_condition_name END AS ground,
    rh.horse_name AS holder_horse_name
FROM jv_mart.record_masters AS rm
LEFT JOIN LATERAL (
    SELECT rh.horse_name
    FROM jv_mart.record_holders AS rh
    WHERE rh.race_id = rm.race_id
      AND rh.record_class_code = rm.record_class_code
    ORDER BY rh.holder_index
    LIMIT 1
) AS rh ON TRUE
WHERE rm.venue_code = :racecourse_code
  AND rm.distance_meters = :distance
  AND (:track_code = '' OR rm.track_code = :track_code)
  AND rm.record_time_seconds IS NOT NULL
  AND (
      CAST(:boundary_date AS date) IS NULL
      OR rm.race_year IS NULL
      OR rm.race_year < EXTRACT(YEAR FROM CAST(:boundary_date AS date))::int
      OR (
          rm.race_year = EXTRACT(YEAR FROM CAST(:boundary_date AS date))::int
          AND rm.month_day ~ '^[0-9]{4}$'
          AND rm.month_day < to_char(CAST(:boundary_date AS date), 'MMDD')
      )
  )
ORDER BY rm.record_time_seconds ASC, rm.race_year DESC NULLS LAST
LIMIT 10
"""

_PACE_ORDER = {
    "high_pace": ("ハイペース (前3F <= 後3F - 1.0s)", 1),
    "even_pace": ("ミドルペース (|前3F - 後3F| < 1.0s)", 2),
    "slow_pace": ("スローペース (前3F >= 後3F + 1.0s)", 3),
}
_GROUND_ORDER = {"良": 1, "稍重": 2, "重": 3, "不良": 4}


def _round_or_none(value: object, digits: int = 3) -> float | None:
    return round(float(value), digits) if isinstance(value, (int, float)) else None


def build_course_distance_insight_tool(database: JvDataDatabase) -> Callable[..., object]:
    """共有read-only DBを注入したcourse_distance_insight関数を作る。"""

    async def course_distance_insight(
        racecourse_code: RacecourseCode = "",
        distance: Distance = 0,
        track_code: TrackCode = "",
        race_code: RaceCode = "",
        lookback_days: LookbackDays = 1825,
    ) -> CourseDistanceInsightOutput:
        """競馬場・距離に特化したペース分布・馬場別タイム基準・レコードを取得する。

        race_codeを指定すると対象コースを自動解決し、ハイ/ミドル/スローの構成比と勝ち馬脚質傾向、
        良・稍重・重・不良別の勝ちタイム平均/中央値/上位25%基準、コースレコードを返す。

        Args:
            racecourse_code: 競馬場コードまたは競馬場名（race_code指定時は省略可）。
            distance: 距離（m）（race_code指定時は省略可）。
            track_code: 走路コード。空文字は全走路（race_code指定時は自動取得）。
            race_code: 基準レースコード。発走前境界の基準にも使う。
            lookback_days: 集計する遡及日数。0は全期間、既定1825日。

        Returns:
            コース条件のペース傾向とタイム基準。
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
        record_rows = await fetch_rows(
            database,
            _RECORD_SQL,
            {
                "racecourse_code": resolved_venue,
                "distance": resolved_distance,
                "track_code": resolved_track,
                "boundary_date": boundary.race_date,
            },
            disable_jit=True,
        )

        summary_row = next((r for r in rows if r.get("section") == "summary"), None)
        track_name = clean_whitespace(summary_row.get("track_name") if summary_row else None) or target_track_name
        avg_rpci = _round_or_none(summary_row.get("val_d") if summary_row else None, 2)
        course_meta = CourseInsightSummary(
            racecourse_code=resolved_venue,
            racecourse_name=clean_whitespace(summary_row.get("venue_name")) if summary_row else None,
            distance_meters=resolved_distance,
            track_code=resolved_track or None,
            track_name=track_name,
            surface=surface_from_track(resolved_track, track_name),
            race_count=int(summary_row["race_count"]) if summary_row else 0,
            evidence_start_date=str(summary_row["min_date"]) if summary_row and summary_row.get("min_date") else None,
            evidence_end_date=str(summary_row["max_date"]) if summary_row and summary_row.get("max_date") else None,
            average_first_three_furlongs=_round_or_none(summary_row.get("val_a") if summary_row else None),
            average_last_three_furlongs=_round_or_none(summary_row.get("val_b") if summary_row else None),
            average_rpci=avg_rpci,
            course_lap_character=classify_lap_regime(avg_rpci),
            average_starters=_round_or_none(summary_row.get("val_c") if summary_row else None, 2),
        )

        pace_raw = [r for r in rows if r.get("section") == "pace"]
        pace_total = sum(int(r.get("race_count") or 0) for r in pace_raw)
        pace_regimes = sorted(
            [
                PaceRegimeInsight(
                    regime=str(r["bucket_key"]),
                    label=_PACE_ORDER.get(str(r["bucket_key"]), (str(r["bucket_key"]), 99))[0],
                    race_count=int(r.get("race_count") or 0),
                    share=round(int(r.get("race_count") or 0) / pace_total, 4) if pace_total > 0 else None,
                    avg_first_3f=_round_or_none(r.get("val_a")),
                    avg_last_3f=_round_or_none(r.get("val_b")),
                    avg_rpci=_round_or_none(r.get("val_d"), 2),
                    avg_winner_last_3f=_round_or_none(r.get("val_c")),
                    winner_forward_rate=(
                        round(int(r["count_a"]) / int(r["count_c"]), 4) if int(r.get("count_c") or 0) > 0 else None
                    ),
                    winner_closer_rate=(
                        round(int(r["count_b"]) / int(r["count_c"]), 4) if int(r.get("count_c") or 0) > 0 else None
                    ),
                )
                for r in pace_raw
            ],
            key=lambda p: _PACE_ORDER.get(p.regime, ("", 99))[1],
        )

        benchmarks = sorted(
            [
                GroundTimeBenchmark(
                    ground=str(r["bucket_key"]),
                    race_count=int(r.get("race_count") or 0),
                    avg_winning_time_seconds=_round_or_none(r.get("val_a")),
                    median_winning_time_seconds=_round_or_none(r.get("val_b")),
                    fast_p25_winning_time_seconds=_round_or_none(r.get("val_c")),
                    avg_winner_last_3f=_round_or_none(r.get("val_d")),
                )
                for r in rows
                if r.get("section") == "ground"
            ],
            key=lambda g: _GROUND_ORDER.get(g.ground, 99),
        )

        course_records = [
            CourseRecordEntry(
                record_class=str(r["record_class"]) if r.get("record_class") else None,
                record_type_name=clean_whitespace(r.get("record_type_name")),
                record_time_seconds=_round_or_none(r.get("record_time_seconds"), 2),
                race_year=int(r["race_year"]) if r.get("race_year") is not None else None,
                month_day=str(r["month_day"]) if r.get("month_day") else None,
                race_name=clean_whitespace(r.get("race_name")),
                grade_name=clean_whitespace(r.get("grade_name")),
                ground=clean_whitespace(r.get("ground")),
                holder_horse_name=clean_whitespace(r.get("holder_horse_name")),
            )
            for r in record_rows
        ]

        return CourseDistanceInsightOutput(
            race_code=race_code or None,
            lookback_days=lookback_days,
            course=course_meta,
            pace_regimes=pace_regimes,
            benchmarks_by_ground=benchmarks,
            course_records=course_records,
            boundary=boundary,
        )

    return course_distance_insight
