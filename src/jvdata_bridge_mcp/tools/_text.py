"""テキスト・馬番・走路・馬場状態の正規化ヘルパー。"""

from __future__ import annotations

import re
from typing import Annotated

from pydantic import Field

FlexibleHorseNumber = Annotated[int | str, Field(description="出走表上の馬番（1〜18、整数または文字列）")]

_SPACE_RE = re.compile(r"[\s\u3000]+")
_HORSE_NUMBER_RE = re.compile(r"(?:0?[1-9]|1[0-8])\Z")
_SENTINEL_MARKERS = ("下記以外", "未設定・未整備時の初期値")


def clean_whitespace(value: object) -> str | None:
    """前後の空白を除き、連続した空白・全角空白を単一スペースへ正規化する。"""

    if value is None:
        return None
    text = _SPACE_RE.sub(" ", str(value)).strip()
    return text or None


def clean_person_name(value: object) -> str | None:
    """騎手・調教師名に含まれる桁合わせ用の全角・半角空白を除去する。"""

    cleaned = clean_whitespace(value)
    if cleaned is None:
        return None
    return cleaned.replace(" ", "")


def clean_sentinel_name(value: object) -> str | None:
    """JVDataコード0等の初期値プレースホルダーをNoneへ正規化する。"""

    cleaned = clean_whitespace(value)
    if cleaned is None:
        return None
    if any(marker in cleaned for marker in _SENTINEL_MARKERS):
        return None
    return cleaned


def normalize_horse_number(value: int | str) -> int:
    """整数またはASCII数字文字列の馬番を1〜18の整数へ正規化する。"""

    if isinstance(value, bool):
        raise ValueError("horse_number must be an integer from 1 to 18")
    if isinstance(value, int):
        if 1 <= value <= 18:
            return value
        raise ValueError("horse_number must be an integer from 1 to 18")
    if isinstance(value, str) and _HORSE_NUMBER_RE.fullmatch(value.strip()) is not None:
        return int(value.strip())
    raise ValueError("horse_number must be an integer from 1 to 18")


def surface_from_track(track_code: object, track_name: object = None) -> str:
    """トラックコード・名称から走路材質(turf/dirt/jump/unknown)を判定する。"""

    code = str(track_code or "").strip()
    name = str(track_name or "")
    if code.startswith("5") or "障害" in name:
        return "jump"
    if code.startswith("1") or "芝" in name:
        return "turf"
    if code.startswith("2") or "ダート" in name:
        return "dirt"
    return "unknown"


def relevant_track_condition(track_code: object, turf_name: object, dirt_name: object) -> str | None:
    """レースの走路材質に対応する馬場状態だけを返し、初期値プレースホルダーを除外する。"""

    surface = surface_from_track(track_code)
    turf = clean_sentinel_name(turf_name)
    dirt = clean_sentinel_name(dirt_name)
    if surface == "turf":
        return turf
    if surface == "dirt":
        return dirt
    return turf or dirt
