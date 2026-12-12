"""3代・5代血統ツリーの展開、インブリード最小祖先集約、近交係数・配合構造算出ヘルパー。"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from jvdata_bridge_mcp.tools._text import clean_whitespace

PEDIGREE_SLOTS: Final[tuple[tuple[int, str, str, int, str], ...]] = (
    (1, "sire", "父", 1, "paternal"),
    (2, "dam", "母", 1, "maternal"),
    (3, "sire_sire", "父父", 2, "paternal"),
    (4, "sire_dam", "父母", 2, "paternal"),
    (5, "dam_sire", "母父", 2, "maternal"),
    (6, "dam_dam", "母母", 2, "maternal"),
    (7, "sire_sire_sire", "父父父", 3, "paternal"),
    (8, "sire_sire_dam", "父父母", 3, "paternal"),
    (9, "sire_dam_sire", "父母父", 3, "paternal"),
    (10, "sire_dam_dam", "父母母", 3, "paternal"),
    (11, "dam_sire_sire", "母父父", 3, "maternal"),
    (12, "dam_sire_dam", "母父母", 3, "maternal"),
    (13, "dam_dam_sire", "母母父", 3, "maternal"),
    (14, "dam_dam_dam", "母母母", 3, "maternal"),
)


def _build_5gen_slots() -> tuple[tuple[int, str, str, int, str], ...]:
    """1〜62番（第1〜5代）の完全二分血統スロット定義を生成する。"""

    by_pos: dict[int, tuple[int, str, str, int, str]] = {slot[0]: slot for slot in PEDIGREE_SLOTS}
    for pos in range(15, 63):
        child_pos = (pos - 1) // 2
        _, child_code, child_name, child_gen, side = by_pos[child_pos]
        is_sire = pos % 2 == 1
        rel_code = f"{child_code}_{'sire' if is_sire else 'dam'}"
        rel_name = f"{child_name}{'父' if is_sire else '母'}"
        by_pos[pos] = (pos, rel_code, rel_name, child_gen + 1, side)
    return tuple(by_pos[pos] for pos in range(1, 63))


PEDIGREE_SLOTS_5GEN: Final[tuple[tuple[int, str, str, int, str], ...]] = _build_5gen_slots()
_SLOT_META_BY_POS: Final[dict[int, tuple[int, str, str, int, str]]] = {slot[0]: slot for slot in PEDIGREE_SLOTS_5GEN}
_EMPTY_BREEDING_ID: Final[str] = "0000000000"


@dataclass(frozen=True, slots=True)
class BroodmareNode:
    """繁殖馬マスタ（jv_mart.broodmares）から引いた1頭分の親子リンク。"""

    broodmare_id: str
    broodmare_name: str | None
    sire_broodmare_id: str | None
    dam_broodmare_id: str | None


@dataclass(frozen=True, slots=True)
class CrossDetail:
    """最小共通祖先へ集約したインブリード（クロス）1件の詳細。"""

    ancestor_name: str
    ancestor_breeding_id: str | None
    generations: tuple[int, ...]
    formula: str
    blood_share: float
    paternal_generations: tuple[int, ...]
    maternal_generations: tuple[int, ...]
    is_cross_side: bool

    @property
    def label(self) -> str:
        return f"{self.ancestor_name} ({self.formula})"


@dataclass(frozen=True, slots=True)
class PedigreeStructureSummary:
    """5代血統表に基づくクロス・近交係数・緊張と緩和（配合構造）要約。"""

    inbreeding_3gen: list[str]
    inbreeding_5gen: list[str]
    cross_details_5gen: list[CrossDetail]
    full_sibling_crosses: list[str]
    inbreeding_coefficient_5gen: float
    mating_structure: str


def _coerce_slots(raw_slots: object) -> list[object]:
    """JSONB配列またはJSON文字列をスロット配列へ変換する。"""

    if isinstance(raw_slots, str):
        try:
            decoded = json.loads(raw_slots)
        except json.JSONDecodeError:
            return []
        return decoded if isinstance(decoded, list) else []
    if isinstance(raw_slots, list):
        return raw_slots
    if isinstance(raw_slots, Sequence) and not isinstance(raw_slots, (bytes, bytearray)):
        return list(raw_slots)
    return []


def clean_breeding_id(value: object) -> str | None:
    """祖先繁殖登録番号を正規化し、空値・全ゼロをNoneとする。"""

    text = str(value or "").strip()
    if not text or text == _EMPTY_BREEDING_ID:
        return None
    return text


def unpack_pedigree(raw_slots: object) -> list[dict[str, object]]:
    """jv_data.horses.pedigree_three_generationsを3代血統リストへ展開する。"""

    slots = _coerce_slots(raw_slots)
    unpacked: list[dict[str, object]] = []
    for idx, (position, relation_code, relation_name, generation, parent_side) in enumerate(PEDIGREE_SLOTS):
        slot = slots[idx] if idx < len(slots) else None
        if isinstance(slot, Mapping):
            breeding_id = clean_breeding_id(slot.get("f018_a"))
            ancestor_name = clean_whitespace(slot.get("f018_b"))
        else:
            breeding_id = None
            ancestor_name = None
        if breeding_id is None and ancestor_name is None:
            continue
        unpacked.append(
            {
                "pedigree_position": position,
                "relation_code": relation_code,
                "relation_name": relation_name,
                "generation": generation,
                "parent_side": parent_side,
                "ancestor_breeding_id": breeding_id,
                "ancestor_name": ancestor_name,
            }
        )
    return unpacked


def expand_pedigree_5gen(
    unpacked_3gen: Sequence[Mapping[str, object]],
    broodmares: Mapping[str, BroodmareNode],
    *,
    max_generation: int = 5,
) -> list[dict[str, object]]:
    """3代血統リストと繁殖馬辞書から最大5代（62スロット）の血統リストを構築する。"""

    capped_gen = max(3, min(max_generation, 5))
    by_pos: dict[int, dict[str, object]] = {}
    for entry in unpacked_3gen:
        pos = entry.get("pedigree_position")
        if isinstance(pos, int) and 1 <= pos <= 14:
            by_pos[pos] = dict(entry)

    if capped_gen >= 4 and broodmares:
        max_parent_pos = 14 if capped_gen == 4 else 30
        for parent_pos in range(7, max_parent_pos + 1):
            parent_entry = by_pos.get(parent_pos)
            if not parent_entry:
                continue
            parent_bid = clean_breeding_id(parent_entry.get("ancestor_breeding_id"))
            if not parent_bid:
                continue
            node = broodmares.get(parent_bid)
            if node is None:
                continue
            for child_slot_pos, anc_bid in (
                (2 * parent_pos + 1, node.sire_broodmare_id),
                (2 * parent_pos + 2, node.dam_broodmare_id),
            ):
                cleaned_anc_bid = clean_breeding_id(anc_bid)
                if not cleaned_anc_bid or child_slot_pos not in _SLOT_META_BY_POS:
                    continue
                anc_node = broodmares.get(cleaned_anc_bid)
                anc_name = clean_whitespace(anc_node.broodmare_name) if anc_node else None
                pos_num, rel_code, rel_name, gen_num, side = _SLOT_META_BY_POS[child_slot_pos]
                by_pos[child_slot_pos] = {
                    "pedigree_position": pos_num,
                    "relation_code": rel_code,
                    "relation_name": rel_name,
                    "generation": gen_num,
                    "parent_side": side,
                    "ancestor_breeding_id": cleaned_anc_bid,
                    "ancestor_name": anc_name,
                }

    return [by_pos[pos] for pos in sorted(by_pos)]


def ancestor_by_relation(unpacked: Sequence[Mapping[str, object]], relation_code: str) -> Mapping[str, object] | None:
    """展開済み血統リストから指定関係の祖先エントリを返す。"""

    for entry in unpacked:
        if entry.get("relation_code") == relation_code:
            return entry
    return None


def _ancestor_identity_key(entry: Mapping[str, object] | None) -> str | None:
    if not entry:
        return None
    breeding_id = clean_breeding_id(entry.get("ancestor_breeding_id"))
    if breeding_id is not None:
        return f"id:{breeding_id}"
    name = clean_whitespace(entry.get("ancestor_name"))
    if name:
        return f"name:{name}"
    return None


def detect_inbreeding_3gen(unpacked: Sequence[Mapping[str, object]]) -> list[str]:
    """3代以内の血統表で重複する最小共通祖先を ``名前 (世代x世代)`` 形式で抽出する。"""

    gen3_only = [e for e in unpacked if isinstance(e.get("generation"), int) and int(e["generation"]) <= 3]
    return [detail.label for detail in analyze_crosses(gen3_only)]


def analyze_crosses(unpacked: Sequence[Mapping[str, object]]) -> list[CrossDetail]:
    """展開済み血統リスト（3〜5代）から派生重複を除いた最小共通祖先クロスを抽出する。

    同一の重複子ノードのみを経由して重複している上位祖先（例: サンデーサイレンス 3x4 が
    ある場合の Halo 4x5）は、子ノードのクロスに完全に包含されるため除外する。
    """

    by_pos: dict[int, Mapping[str, object]] = {}
    occurrences: dict[str, list[int]] = {}
    best_name: dict[str, str] = {}
    best_bid: dict[str, str | None] = {}

    for entry in unpacked:
        pos = entry.get("pedigree_position")
        gen = entry.get("generation")
        if not isinstance(pos, int) or not isinstance(gen, int):
            continue
        key = _ancestor_identity_key(entry)
        if key is None:
            continue
        by_pos[pos] = entry
        occurrences.setdefault(key, []).append(pos)
        name = (
            clean_whitespace(entry.get("ancestor_name")) or clean_breeding_id(entry.get("ancestor_breeding_id")) or ""
        )
        if len(name) > len(best_name.get(key, "")):
            best_name[key] = name
        bid = clean_breeding_id(entry.get("ancestor_breeding_id"))
        if bid and not best_bid.get(key):
            best_bid[key] = bid

    def child_towards_subject_key(pos: int) -> str:
        if pos <= 2:
            return f"root_parent:{pos}"
        child_pos = (pos - 1) // 2
        child_id = _ancestor_identity_key(by_pos.get(child_pos))
        return child_id if child_id is not None else f"slot:{child_pos}"

    details: list[CrossDetail] = []
    for key, positions in occurrences.items():
        if len(positions) < 2:
            continue
        distinct_children = {child_towards_subject_key(pos) for pos in positions}
        if len(distinct_children) < 2:
            continue
        name = best_name.get(key)
        if not name:
            continue
        gens = tuple(sorted(int(by_pos[pos]["generation"]) for pos in positions))
        pat_gens = tuple(
            sorted(int(by_pos[pos]["generation"]) for pos in positions if by_pos[pos].get("parent_side") == "paternal")
        )
        mat_gens = tuple(
            sorted(int(by_pos[pos]["generation"]) for pos in positions if by_pos[pos].get("parent_side") == "maternal")
        )
        formula = "x".join(str(g) for g in gens)
        blood_share = round(sum(0.5**g for g in gens), 6)
        details.append(
            CrossDetail(
                ancestor_name=name,
                ancestor_breeding_id=best_bid.get(key),
                generations=gens,
                formula=formula,
                blood_share=blood_share,
                paternal_generations=pat_gens,
                maternal_generations=mat_gens,
                is_cross_side=bool(pat_gens and mat_gens),
            )
        )

    details.sort(key=lambda d: (d.generations, -d.blood_share, d.ancestor_name))
    return details


def compute_inbreeding_coefficient_5gen(unpacked: Sequence[Mapping[str, object]]) -> float:
    """5代血統表に基づくWright近交係数 F_5gen を最小共通祖先ループから算出する。"""

    by_pos: dict[int, Mapping[str, object]] = {}
    occurrences: dict[str, list[int]] = {}
    for entry in unpacked:
        pos = entry.get("pedigree_position")
        gen = entry.get("generation")
        if not isinstance(pos, int) or not isinstance(gen, int) or gen > 5:
            continue
        key = _ancestor_identity_key(entry)
        if key is None:
            continue
        by_pos[pos] = entry
        occurrences.setdefault(key, []).append(pos)

    def child_towards_subject_key(pos: int) -> str:
        if pos <= 2:
            return f"root_parent:{pos}"
        child_pos = (pos - 1) // 2
        return _ancestor_identity_key(by_pos.get(child_pos)) or f"slot:{child_pos}"

    coi = 0.0
    for positions in occurrences.values():
        paternal = [p for p in positions if by_pos[p].get("parent_side") == "paternal"]
        maternal = [m for m in positions if by_pos[m].get("parent_side") == "maternal"]
        if not paternal or not maternal:
            continue
        for p in paternal:
            cp = child_towards_subject_key(p)
            gp = int(by_pos[p]["generation"])
            for m in maternal:
                if cp == child_towards_subject_key(m):
                    continue
                gm = int(by_pos[m]["generation"])
                coi += 0.5 ** (gp + gm - 1)
    return round(coi, 6)


def detect_full_sibling_crosses(
    unpacked: Sequence[Mapping[str, object]],
    broodmares: Mapping[str, BroodmareNode] | None = None,
) -> list[str]:
    """異なる個体同士で父母が完全一致する全きょうだいクロス（例: ディープインパクト×ブラックタイド）を検出する。"""

    by_pos: dict[int, Mapping[str, object]] = {
        int(e["pedigree_position"]): e for e in unpacked if isinstance(e.get("pedigree_position"), int)
    }
    parent_pair_groups: dict[tuple[str, str], dict[str, tuple[str, list[int]]]] = {}

    for pos, entry in by_pos.items():
        gen = entry.get("generation")
        if not isinstance(gen, int) or gen > 4:
            continue
        self_key = _ancestor_identity_key(entry)
        self_name = clean_whitespace(entry.get("ancestor_name"))
        if not self_key or not self_name:
            continue

        sire_entry = by_pos.get(2 * pos + 1)
        dam_entry = by_pos.get(2 * pos + 2)
        sire_key = _ancestor_identity_key(sire_entry)
        dam_key = _ancestor_identity_key(dam_entry)

        if (not sire_key or not dam_key) and broodmares:
            bid = clean_breeding_id(entry.get("ancestor_breeding_id"))
            node = broodmares.get(bid) if bid else None
            if node:
                s_bid = clean_breeding_id(node.sire_broodmare_id)
                d_bid = clean_breeding_id(node.dam_broodmare_id)
                if s_bid and d_bid:
                    sire_key = sire_key or f"id:{s_bid}"
                    dam_key = dam_key or f"id:{d_bid}"

        if not sire_key or not dam_key:
            continue
        siblings = parent_pair_groups.setdefault((sire_key, dam_key), {})
        label, gens = siblings.setdefault(self_key, (self_name, []))
        gens.append(gen)
        if len(self_name) > len(label):
            siblings[self_key] = (self_name, gens)

    results: list[tuple[list[int], str]] = []
    for siblings in parent_pair_groups.values():
        if len(siblings) < 2:
            continue
        ordered_sibs = sorted(siblings.values(), key=lambda item: (min(item[1]), item[0]))
        names = "×".join(name for name, _ in ordered_sibs)
        all_gens = sorted(g for _, gens in ordered_sibs for g in gens)
        formula = "x".join(str(g) for g in all_gens)
        results.append((all_gens, f"{names} ({formula})"))

    results.sort(key=lambda item: (item[0], item[1]))
    return [label for _, label in results]


def classify_mating_structure(crosses_5gen: Sequence[CrossDetail], coi_5gen: float) -> str:
    """5代クロスと近交係数から配合構造（緊張と緩和）を分類する。

    - ``outcross``: 5代以内に父系×母系クロスなし（アウトブリード・緩和主体）
    - ``close_inbreeding``: F >= 0.03125（3x3相当以上）または2代を含む強クロス（強い緊張）
    - ``linebreeding``: 3x4（血量18.75%）・4x4・4x5等の標準ラインブリード
    - ``distant_linebreeding``: 5x5または片親内のみの遠縁クロス
    """

    cross_side = [c for c in crosses_5gen if c.is_cross_side]
    if not cross_side and coi_5gen <= 0.0:
        if crosses_5gen:
            return "single_side_linebreeding"
        return "outcross"
    min_gen = min((min(c.generations) for c in cross_side), default=5)
    if coi_5gen >= 0.03125 or min_gen <= 2:
        return "close_inbreeding"
    if coi_5gen >= 0.0078125 or any(g <= 4 for c in cross_side for g in c.generations):
        return "linebreeding"
    return "distant_linebreeding"


def summarize_pedigree_structure(
    unpacked_5gen: Sequence[Mapping[str, object]],
    broodmares: Mapping[str, BroodmareNode] | None = None,
) -> PedigreeStructureSummary:
    """5代血統リストから3代/5代クロス、全きょうだいクロス、近交係数、配合構造を一括算出する。"""

    inbreeding_3gen = detect_inbreeding_3gen(unpacked_5gen)
    crosses_5gen = analyze_crosses(unpacked_5gen)
    coi_5gen = compute_inbreeding_coefficient_5gen(unpacked_5gen)
    full_sibs = detect_full_sibling_crosses(unpacked_5gen, broodmares)
    structure = classify_mating_structure(crosses_5gen, coi_5gen)
    return PedigreeStructureSummary(
        inbreeding_3gen=inbreeding_3gen,
        inbreeding_5gen=[c.label for c in crosses_5gen],
        cross_details_5gen=crosses_5gen,
        full_sibling_crosses=full_sibs,
        inbreeding_coefficient_5gen=coi_5gen,
        mating_structure=structure,
    )
