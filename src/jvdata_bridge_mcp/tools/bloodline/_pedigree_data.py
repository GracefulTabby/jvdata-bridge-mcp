"""3代血統JSON配列の展開と近親交配（インブリード）検出ヘルパー。"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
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

_EMPTY_BREEDING_ID: Final[str] = "0000000000"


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


def ancestor_by_relation(unpacked: Sequence[Mapping[str, object]], relation_code: str) -> Mapping[str, object] | None:
    """展開済み血統リストから指定関係の祖先エントリを返す。"""

    for entry in unpacked:
        if entry.get("relation_code") == relation_code:
            return entry
    return None


def detect_inbreeding_3gen(unpacked: Sequence[Mapping[str, object]]) -> list[str]:
    """3代以内の血統表で重複する祖先を ``名前 (世代x世代)`` 形式で抽出する。"""

    occurrences: dict[str, tuple[str, list[int]]] = {}
    for entry in unpacked:
        name = clean_whitespace(entry.get("ancestor_name"))
        if not name:
            continue
        breeding_id = clean_breeding_id(entry.get("ancestor_breeding_id"))
        key = f"id:{breeding_id}" if breeding_id is not None else f"name:{name}"
        gen = entry.get("generation")
        if not isinstance(gen, int):
            continue
        label, gens = occurrences.setdefault(key, (name, []))
        gens.append(gen)
        if len(name) > len(label):
            occurrences[key] = (name, gens)

    results: list[tuple[list[int], str]] = []
    for name, gens in occurrences.values():
        if len(gens) < 2:
            continue
        ordered = sorted(gens)
        formula = "x".join(str(g) for g in ordered)
        results.append((ordered, f"{name} ({formula})"))
    results.sort(key=lambda item: (item[0], item[1]))
    return [label for _, label in results]
