"""公式RAの年齢別競走条件・種別・記号・重量種別を正規化する共通Fact。"""

from __future__ import annotations

from pydantic import BaseModel, Field

CLASS_NAMES = {
    "005": "1勝クラス",
    "010": "2勝クラス",
    "016": "3勝クラス",
    "701": "新馬",
    "702": "未出走",
    "703": "未勝利",
    "999": "オープン",
}
CLASS_RANKS = {"005": 30, "010": 40, "016": 50, "701": 5, "702": 5, "703": 10, "999": 60}


class OfficialClassFact(BaseModel):
    condition_codes_by_age: dict[str, str] = Field(default_factory=dict)
    applicable_condition_code: str | None = None
    applicable_horse_age: int | None = None
    class_name: str | None = None
    class_rank: int | None = None
    grade_code: str | None = None
    grade_name: str | None = None
    age_condition_name: str | None = None
    weight_type_name: str | None = None
    race_symbol_name: str | None = None
    is_female_only: bool | None = None
    classification_status: str = "unknown"
    source_race_code: str | None = None


def format_class_fact_id(race_code: str, applicable_horse_age: object) -> str:
    """クラスFact識別子を生成する。年齢不明時はrace単位の識別子を返す。"""

    if isinstance(applicable_horse_age, int) and not isinstance(applicable_horse_age, bool):
        return f"jra-class:{race_code}:age{applicable_horse_age}"
    return f"jra-class:{race_code}:race"


def source_race_key_sql(race_id: str) -> str:
    """公式RAの自然キーをrace_idから同じ順序・空白なしの表記にする。"""

    fields = (("f004", 1, 4), ("f005", 5, 4), ("f006", 9, 2), ("f007", 11, 2), ("f008", 13, 2), ("f009", 15, 2))
    args = ", ".join(f"'{key}', substring({race_id} FROM {start} FOR {size})" for key, start, size in fields)
    return f"replace(jsonb_build_object({args})::text, ' ', '')"


def class_join_sql(race_alias: str, output_alias: str, horse_age: str = "NULL::int") -> str:
    """年齢指定を優先し、年齢不明時は全条件一致または最若年条件でクラスと属性を補完する。"""

    key = source_race_key_sql(f"{race_alias}.race_id")
    names = " ".join(f"WHEN '{code}' THEN '{name}'" for code, name in CLASS_NAMES.items())
    ranks = " ".join(f"WHEN '{code}' THEN {rank}" for code, rank in CLASS_RANKS.items())
    return f"""
LEFT JOIN LATERAL (
    WITH raw_fields AS (
        SELECT DISTINCT ON (s.field_name) s.field_name, s.value_text
        FROM jv_data.source_field_values s
        WHERE s.record_type = 'RA' AND s.natural_key = {key}
          AND s.field_name IN (
            '競走条件コード 2歳条件', '競走条件コード 3歳条件',
            '競走条件コード 4歳条件', '競走条件コード 5歳以上条件',
            '競走条件コード 最若年条件',
            '競走種別コード', '競走記号コード', '重量種別コード'
          )
        ORDER BY s.field_name, s.artifact_hash DESC
    ), codes AS (
        SELECT
            COALESCE(
                jsonb_object_agg(
                    CASE field_name
                        WHEN '競走条件コード 2歳条件' THEN '2'
                        WHEN '競走条件コード 3歳条件' THEN '3'
                        WHEN '競走条件コード 4歳条件' THEN '4'
                        WHEN '競走条件コード 5歳以上条件' THEN '5+'
                        WHEN '競走条件コード 最若年条件' THEN 'youngest'
                    END,
                    value_text
                ) FILTER (WHERE field_name LIKE '競走条件コード%'),
                '{{}}'::jsonb
            ) AS code_by_age,
            COUNT(DISTINCT NULLIF(value_text, '000')) FILTER (WHERE field_name LIKE '競走条件コード%') AS distinct_conditions,
            MIN(NULLIF(value_text, '000')) FILTER (WHERE field_name LIKE '競走条件コード%') AS sole_code,
            MAX(value_text) FILTER (WHERE field_name = '競走種別コード') AS race_type_code,
            MAX(value_text) FILTER (WHERE field_name = '競走記号コード') AS race_symbol_code,
            MAX(value_text) FILTER (WHERE field_name = '重量種別コード') AS weight_type_code
        FROM raw_fields
    ), applied AS (
        SELECT
            codes.*,
            COALESCE(
                NULLIF(code_by_age ->> CASE WHEN ({horse_age}) >= 5 THEN '5+' ELSE ({horse_age})::text END, '000'),
                CASE WHEN ({horse_age}) IS NULL AND distinct_conditions = 1 THEN sole_code END,
                CASE WHEN ({horse_age}) IS NULL THEN NULLIF(code_by_age ->> 'youngest', '000') END
            ) AS code
        FROM codes
    )
    SELECT
        CASE a.code {names} ELSE ref.name END AS class_name,
        CASE a.code {ranks} ELSE NULL END AS class_rank,
        NULLIF(NULLIF(rt.name, ''), '未設定・未整備時の初期値(主に地方競馬・海外国際レースに関するデータ)') AS age_condition_name,
        CASE WHEN wt.code = '0' THEN NULL ELSE wt.name END AS weight_type_name,
        CASE WHEN sym.code = '000' THEN NULL ELSE sym.name END AS race_symbol_name,
        CASE
            WHEN sym.code IS NULL THEN NULL
            WHEN sym.code IN ('020', '021', '023', '024', 'A20', 'A21', 'A23', 'A24', 'N20', 'N21', 'N23', 'N24') THEN TRUE
            WHEN position('牝' in COALESCE(sym.name, '')) > 0 AND position('牡' in COALESCE(sym.name, '')) = 0 THEN TRUE
            ELSE FALSE
        END AS is_female_only,
        jsonb_build_object(
            'condition_codes_by_age', a.code_by_age,
            'applicable_condition_code', a.code,
            'applicable_horse_age', ({horse_age}),
            'class_name', CASE a.code {names} ELSE ref.name END,
            'class_rank', CASE a.code {ranks} ELSE NULL END,
            'grade_code', {race_alias}.grade_code,
            'grade_name', {race_alias}.grade_name,
            'age_condition_name', NULLIF(NULLIF(rt.name, ''), '未設定・未整備時の初期値(主に地方競馬・海外国際レースに関するデータ)'),
            'weight_type_name', CASE WHEN wt.code = '0' THEN NULL ELSE wt.name END,
            'race_symbol_name', CASE WHEN sym.code = '000' THEN NULL ELSE sym.name END,
            'is_female_only', CASE
                WHEN sym.code IS NULL THEN NULL
                WHEN sym.code IN ('020', '021', '023', '024', 'A20', 'A21', 'A23', 'A24', 'N20', 'N21', 'N23', 'N24') THEN TRUE
                WHEN position('牝' in COALESCE(sym.name, '')) > 0 AND position('牡' in COALESCE(sym.name, '')) = 0 THEN TRUE
                ELSE FALSE
            END,
            'classification_status', CASE
                WHEN a.code IS NULL THEN 'unknown'
                WHEN NULLIF(a.code_by_age ->> CASE WHEN ({horse_age}) >= 5 THEN '5+' ELSE ({horse_age})::text END, '000') IS NOT NULL
                    THEN 'age_condition'
                WHEN a.distinct_conditions = 1 THEN 'consistent_conditions'
                ELSE 'youngest_condition'
            END,
            'source_race_code', {race_alias}.race_id
        ) AS class_fact
    FROM applied a
    LEFT JOIN jv_ref.code_2007_race_conditions ref ON ref.code = a.code
    LEFT JOIN jv_ref.code_2005_race_types rt ON rt.code = a.race_type_code
    LEFT JOIN jv_ref.code_2006_race_symbols sym ON sym.code = a.race_symbol_code
    LEFT JOIN jv_ref.code_2008_weight_types wt ON wt.code = a.weight_type_code
) {output_alias} ON TRUE
"""
