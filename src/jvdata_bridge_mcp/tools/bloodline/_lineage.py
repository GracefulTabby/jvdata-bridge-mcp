"""JRA-VAN公式の系統情報（BT）・繁殖馬マスタ（HN）を用いた父系・母父系統解決と5代展開SQL。"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from jvdata_bridge_mcp.database import JvDataDatabase
from jvdata_bridge_mcp.tools._runtime import fetch_rows as _default_fetch_rows
from jvdata_bridge_mcp.tools._text import clean_whitespace
from jvdata_bridge_mcp.tools.bloodline._pedigree_data import (
    BroodmareNode,
    PedigreeStructureSummary,
    clean_breeding_id,
    expand_pedigree_5gen,
    summarize_pedigree_structure,
)

fetch_rows = _default_fetch_rows

_MAJOR_SYSTEM_PREFIXES: Final[tuple[tuple[str, str, str], ...]] = (
    ("0101080201010201", "sunday_silence", "サンデーサイレンス系"),
    ("01010802010101", "roberto", "ロベルト系"),
    ("01010802", "turn_to_other", "ターントゥ系"),
    ("0101090101", "mr_prospector", "ミスタープロスペクター系"),
    ("010109", "native_dancer_other", "ネイティヴダンサー系"),
    ("0101080301", "northern_dancer", "ノーザンダンサー系"),
    ("01010803", "northern_dancer", "ニアークティック系"),
    ("0101080103", "bold_ruler", "ボールドルーラー系"),
    ("01010801", "nasrullah", "ナスルーラ系"),
    ("01", "darley_other", "エクリプス他系"),
    ("02", "herod", "ヘロド系"),
    ("03", "matchem", "マンノウォー系"),
)

_SUNDAY_SILENCE_SYS_ID: Final[str] = "0101080201010201"


@dataclass(frozen=True, slots=True)
class LineageSystem:
    """種牡馬の公式JRA-VAN系統（小系統・大系統）。"""

    stallion_id: str
    system_id: str | None
    sub_system_name: str | None
    major_system_code: str | None
    major_system_name: str | None


_EXPAND_5GEN_SQL: Final[str] = """
WITH seed AS MATERIALIZED (
    SELECT broodmare_id, broodmare_name, sire_broodmare_id, dam_broodmare_id
    FROM jv_mart.broodmares
    WHERE broodmare_id = ANY(:seed_ids)
), g4_ids AS MATERIALIZED (
    SELECT DISTINCT id FROM (
        SELECT sire_broodmare_id AS id FROM seed
        UNION
        SELECT dam_broodmare_id AS id FROM seed
    ) AS s
    WHERE id IS NOT NULL AND id <> '' AND id <> '0000000000'
), g4 AS MATERIALIZED (
    SELECT broodmare_id, broodmare_name, sire_broodmare_id, dam_broodmare_id
    FROM jv_mart.broodmares
    WHERE broodmare_id = ANY(ARRAY(SELECT id FROM g4_ids))
), g5_ids AS MATERIALIZED (
    SELECT DISTINCT id FROM (
        SELECT sire_broodmare_id AS id FROM g4
        UNION
        SELECT dam_broodmare_id AS id FROM g4
    ) AS s
    WHERE id IS NOT NULL AND id <> '' AND id <> '0000000000'
), g5 AS MATERIALIZED (
    SELECT broodmare_id, broodmare_name, NULL::text AS sire_broodmare_id, NULL::text AS dam_broodmare_id
    FROM jv_mart.broodmares
    WHERE broodmare_id = ANY(ARRAY(SELECT id FROM g5_ids))
)
SELECT * FROM seed
UNION ALL SELECT * FROM g4
UNION ALL SELECT * FROM g5
"""

_RESOLVE_LINEAGE_SQL: Final[str] = """
WITH RECURSIVE bt AS MATERIALIZED (
    SELECT btrim(broodmare_id) AS broodmare_id, btrim(system_id) AS system_id, btrim(system_name) AS system_name
    FROM jv_mart.bloodline_systems
    WHERE broodmare_id IS NOT NULL AND system_id IS NOT NULL
), male_line AS (
    SELECT
        bm.broodmare_id AS root_id,
        0 AS depth,
        bm.broodmare_id,
        bm.broodmare_name,
        bm.sire_broodmare_id
    FROM jv_mart.broodmares AS bm
    WHERE bm.broodmare_id = ANY(:stallion_ids)
    UNION ALL
    SELECT
        ml.root_id,
        ml.depth + 1,
        parent.broodmare_id,
        parent.broodmare_name,
        parent.sire_broodmare_id
    FROM male_line AS ml
    JOIN jv_mart.broodmares AS parent ON parent.broodmare_id = ml.sire_broodmare_id
    WHERE ml.depth < 14
      AND ml.sire_broodmare_id IS NOT NULL
      AND ml.sire_broodmare_id <> ''
      AND ml.sire_broodmare_id <> '0000000000'
), matched AS (
    SELECT
        ml.root_id,
        (ARRAY_AGG(bt.system_id ORDER BY ml.depth ASC) FILTER (WHERE bt.system_id IS NOT NULL))[1] AS nearest_sys_id,
        (ARRAY_AGG(bt.system_name ORDER BY ml.depth ASC) FILTER (WHERE bt.system_name IS NOT NULL))[1] AS nearest_sys_name,
        (ARRAY_AGG(ml.depth ORDER BY ml.depth ASC) FILTER (WHERE bt.system_id IS NOT NULL))[1] AS nearest_depth
    FROM male_line AS ml
    LEFT JOIN bt ON bt.broodmare_id = ml.broodmare_id
    GROUP BY ml.root_id
)
SELECT
    m.root_id AS stallion_id,
    m.nearest_sys_id,
    m.nearest_sys_name,
    m.nearest_depth,
    child.broodmare_name AS direct_branch_name
FROM matched AS m
LEFT JOIN male_line AS child
  ON child.root_id = m.root_id
 AND m.nearest_depth IS NOT NULL
 AND m.nearest_depth >= 1
 AND child.depth = m.nearest_depth - 1
"""


def _can_query(database: object) -> bool:
    return fetch_rows is not _default_fetch_rows or hasattr(database, "read_connection")


def classify_major_system(system_id: str | None) -> tuple[str | None, str | None]:
    """公式BT系統コードの前方一致から大系統コード・大系統名を返す。"""

    if not system_id:
        return None, None
    cleaned = system_id.strip()
    for prefix, code, label in _MAJOR_SYSTEM_PREFIXES:
        if cleaned.startswith(prefix):
            return code, label
    return None, None


def _format_sub_system_label(raw_name: str | None) -> str | None:
    cleaned = clean_whitespace(raw_name)
    if not cleaned:
        return None
    return cleaned if cleaned.endswith("系") else f"{cleaned}系"


def build_lineage_system(row: Mapping[str, object]) -> LineageSystem:
    """SQL解決行1件から小系統・大系統オブジェクトを構築する。"""

    stallion_id = str(row.get("stallion_id") or "").strip()
    sys_id = str(row["nearest_sys_id"]).strip() if row.get("nearest_sys_id") else None
    sys_name = clean_whitespace(row.get("nearest_sys_name"))
    depth = int(row["nearest_depth"]) if row.get("nearest_depth") is not None else None
    direct_branch = clean_whitespace(row.get("direct_branch_name"))

    major_code, major_name = classify_major_system(sys_id)
    if sys_id == _SUNDAY_SILENCE_SYS_ID and depth is not None and depth >= 1 and direct_branch:
        sub_name = _format_sub_system_label(direct_branch)
    else:
        sub_name = _format_sub_system_label(sys_name)

    return LineageSystem(
        stallion_id=stallion_id,
        system_id=sys_id,
        sub_system_name=sub_name,
        major_system_code=major_code,
        major_system_name=major_name,
    )


async def fetch_broodmares_5gen(
    database: JvDataDatabase,
    unpacked_3gen_list: Sequence[Sequence[Mapping[str, object]]],
) -> dict[str, BroodmareNode]:
    """複数馬の3代血統リストから第4・第5代展開および全きょうだい判定に必要な繁殖馬を一括取得する。"""

    if not _can_query(database):
        return {}
    seed_ids: set[str] = set()
    for unpacked in unpacked_3gen_list:
        for entry in unpacked:
            bid = clean_breeding_id(entry.get("ancestor_breeding_id"))
            if bid:
                seed_ids.add(bid)
    if not seed_ids:
        return {}

    rows = await fetch_rows(database, _EXPAND_5GEN_SQL, {"seed_ids": sorted(seed_ids)}, disable_jit=True)
    nodes: dict[str, BroodmareNode] = {}
    for row in rows:
        bid = clean_breeding_id(row.get("broodmare_id"))
        if not bid or bid in nodes:
            continue
        nodes[bid] = BroodmareNode(
            broodmare_id=bid,
            broodmare_name=clean_whitespace(row.get("broodmare_name")),
            sire_broodmare_id=clean_breeding_id(row.get("sire_broodmare_id")),
            dam_broodmare_id=clean_breeding_id(row.get("dam_broodmare_id")),
        )
    return nodes


async def resolve_stallion_lineages(
    database: JvDataDatabase,
    stallion_ids: Iterable[str | None],
) -> dict[str, LineageSystem]:
    """繁殖登録番号の集合に対して、父系遡及とBTマスタ照合で小系統・大系統を一括解決する。"""

    if not _can_query(database):
        return {}
    cleaned_ids = sorted({bid for raw in stallion_ids if (bid := clean_breeding_id(raw)) is not None})
    if not cleaned_ids:
        return {}
    rows = await fetch_rows(database, _RESOLVE_LINEAGE_SQL, {"stallion_ids": cleaned_ids}, disable_jit=True)
    result: dict[str, LineageSystem] = {}
    for row in rows:
        sid = clean_breeding_id(row.get("stallion_id"))
        if sid:
            result[sid] = build_lineage_system(row)
    return result


async def analyze_runners_5gen_and_lineage(
    database: JvDataDatabase,
    unpacked_3gen_by_key: Mapping[str, Sequence[Mapping[str, object]]],
    extra_stallion_ids: Iterable[str | None] = (),
) -> tuple[
    dict[str, list[dict[str, object]]],
    dict[str, PedigreeStructureSummary],
    dict[str, LineageSystem],
]:
    """複数馬の5代血統展開・クロス/配合構造解析・種牡馬系統解決を2クエリで一括実行する。"""

    broodmares = await fetch_broodmares_5gen(database, list(unpacked_3gen_by_key.values()))
    expanded_by_key: dict[str, list[dict[str, object]]] = {}
    summary_by_key: dict[str, PedigreeStructureSummary] = {}
    stallion_ids: set[str] = {
        bid for raw in extra_stallion_ids if (bid := clean_breeding_id(raw)) is not None
    }

    for key, unpacked_3gen in unpacked_3gen_by_key.items():
        expanded = expand_pedigree_5gen(unpacked_3gen, broodmares, max_generation=5)
        expanded_by_key[key] = expanded
        summary_by_key[key] = summarize_pedigree_structure(expanded, broodmares)
        for entry in unpacked_3gen:
            if entry.get("relation_code") in {"sire", "dam_sire"}:
                bid = clean_breeding_id(entry.get("ancestor_breeding_id"))
                if bid:
                    stallion_ids.add(bid)

    lineages = await resolve_stallion_lineages(database, stallion_ids)
    return expanded_by_key, summary_by_key, lineages


def shrink_hierarchical_rate(
    successes: int,
    starts: int,
    prior_rate: float | None,
    *,
    prior_starts: int = 15,
) -> tuple[float | None, float | None]:
    """経験ベイズ階層縮小推定 (raw_rate, shrunk_rate) を返す。"""

    if starts <= 0:
        return None, None
    raw = round(successes / starts, 4)
    if prior_rate is None:
        return raw, None
    shrunk = round((successes + prior_starts * float(prior_rate)) / (starts + prior_starts), 4)
    return raw, shrunk
