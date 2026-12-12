"""同名祖先の区別、自己実績除外、5代クロス最小祖先集約、公式系統解決、ニックス縮小推定を検証する。"""

import asyncio

import pytest

from jvdata_bridge_mcp.tools.bloodline import _lineage as lineage_module
from jvdata_bridge_mcp.tools.bloodline import distance_bias as module
from jvdata_bridge_mcp.tools.bloodline._pedigree_data import (
    BroodmareNode,
    expand_pedigree_5gen,
    summarize_pedigree_structure,
    unpack_pedigree,
)


def test_family_evidence_uses_stable_parent_ids_and_excludes_target(monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    async def read(database: object, sql: str, params: dict[str, object], **kwargs: object) -> list[dict[str, object]]:
        if sql == module._TARGET_SQL:
            return [
                dict(
                    horse_number=1,
                    horse_id="target",
                    horse_name="T",
                    race_date="2026-09-22",
                    distance_meters=1800,
                    surface="turf",
                )
            ]
        if sql == module._PARENT_SQL:
            return [
                dict(
                    horse_id="target",
                    pedigree_three_generations=[
                        {"f018_a": "sire01", "f018_b": "same_name"},
                        {"f018_a": "dam01", "f018_b": "same_name"},
                    ],
                )
            ]
        if sql == module._RELATIVE_SQL:
            return [
                dict(horse_id="target", sire_id="sire01", dam_id="dam01"),
                dict(horse_id="sibling", sire_id="sire01", dam_id="dam02"),
                dict(horse_id="unrelated", sire_id="sire02", dam_id="dam02"),
            ]
        if sql == module._SQL:
            links = json.loads(params["links"])
            assert links == [{"family_key": "target:sire:sire01", "horse_id": "sibling"}]
            assert params["relative_horse_ids"] == ["sibling"]
            return [dict(family_key="target:sire:sire01", starts=10, wins=2, top3_finishes=4, sample_horses=1)]
        assert sql == module._BASELINE_SQL
        return [{"rate": 0.1}]

    monkeypatch.setattr(module, "fetch_rows", read)
    out = asyncio.run(module.build_bloodline_distance_bias_tool(object())("r"))
    sire, dam = out.biases
    assert sire.raw_win_rate == 0.2
    assert sire.shrunk_win_rate == pytest.approx(4 / 30)
    assert sire.sample_horses == 1 and sire.target_excluded
    assert dam.starts == 0 and dam.raw_win_rate is None and dam.shrunk_win_rate is None
    assert dam.raw_top3_rate is None and dam.shrunk_top3_rate is None
    assert sire.ancestor_breeding_id != dam.ancestor_breeding_id
    assert sire.raw_top3_rate == pytest.approx(0.4)
    assert len(out.runner_pedigrees) == 1
    assert out.runner_pedigrees[0].mating_structure == "outcross"


def test_bloodline_fetch_pedigree_unpacks_14_slots_and_inbreeding(monkeypatch: pytest.MonkeyPatch) -> None:
    from jvdata_bridge_mcp.tools.bloodline import pedigree as pedigree_module

    slots = [{"f018_a": f"id{i:02d}", "f018_b": f"祖先{i}"} for i in range(14)]
    slots[2] = {"f018_a": "ss00", "f018_b": "サンデーサイレンス"}
    slots[10] = {"f018_a": "ss00", "f018_b": "サンデーサイレンス"}

    async def fake_fetch(*_args: object, **_kwargs: object) -> list[dict[str, object]]:
        return [
            {
                "race_code": "2026121306050411",
                "horse_number": 5,
                "horse_id": "2021100005",
                "horse_name": "テスト馬",
                "pedigree_three_generations": slots,
            }
        ]

    monkeypatch.setattr(pedigree_module, "fetch_rows", fake_fetch)
    out = asyncio.run(pedigree_module.build_bloodline_fetch_pedigree_tool(object())(5, "2026121306050411"))
    assert out.horse_number == 5
    assert out.sire_name == "祖先0"
    assert out.dam_name == "祖先1"
    assert out.dam_sire_name == "祖先4"
    assert out.inbreeding_3gen == ["サンデーサイレンス (2x3)"]
    assert out.inbreeding_5gen == ["サンデーサイレンス (2x3)"]
    assert out.inbreeding_coefficient_5gen == pytest.approx(0.0625)
    assert out.mating_structure == "close_inbreeding"
    assert len(out.pedigrees) == 14


def test_5gen_minimal_ancestor_collapsing_and_full_sibling_crosses() -> None:
    # 父父(pos=3)=ディープインパクト、母母父(pos=13)=ブラックタイド、母父父父(pos=23)=サンデーサイレンスではなく
    # まず標準的なサンデーサイレンス 3x4 (pos=7 と pos=21) を構成し、Halo (pos=15 と pos=43) が派生重複として抑制されることを検証する。
    slots = [{"f018_a": f"anc{i:02d}", "f018_b": f"Ancestor{i}"} for i in range(14)]
    slots[6] = {"f018_a": "ss_id", "f018_b": "サンデーサイレンス"}  # pos 7 (父父父, gen 3)
    slots[10] = {"f018_a": "ss_mare", "f018_b": "サンデー牝馬"}  # pos 11 (母父父/母系3代, gen 3) -> child pos 21, 22

    broodmares = {
        "ss_id": BroodmareNode("ss_id", "サンデーサイレンス", "halo_id", "wishing_id"),
        "ss_mare": BroodmareNode("ss_mare", "サンデー牝馬", "ss_id", "other_dam"),
        "halo_id": BroodmareNode("halo_id", "Halo", "htr_id", "cosmah_id"),
        "wishing_id": BroodmareNode("wishing_id", "Wishing Well", None, None),
        "other_dam": BroodmareNode("other_dam", "OtherDam", None, None),
        "htr_id": BroodmareNode("htr_id", "Hail to Reason", None, None),
        "cosmah_id": BroodmareNode("cosmah_id", "Cosmah", None, None),
    }
    unpacked_3gen = unpack_pedigree(slots)
    expanded = expand_pedigree_5gen(unpacked_3gen, broodmares, max_generation=5)
    summary = summarize_pedigree_structure(expanded, broodmares)

    # Haloはpos=15とpos=43の両方に出現するが、どちらもサンデーサイレンス経由なので抑制される
    assert summary.inbreeding_3gen == []
    assert summary.inbreeding_5gen == ["サンデーサイレンス (3x4)"]
    assert summary.cross_details_5gen[0].blood_share == pytest.approx(0.1875)
    assert summary.inbreeding_coefficient_5gen == pytest.approx(1 / 64)
    assert summary.mating_structure == "linebreeding"

    # 全きょうだいクロス: pos=3 ディープインパクト と pos=5 ブラックタイド が同じ父母 (ss_id, wind_id) を持つケース
    sib_slots = [{"f018_a": f"x{i:02d}", "f018_b": f"馬{i}"} for i in range(14)]
    sib_slots[2] = {"f018_a": "deep_id", "f018_b": "ディープインパクト"}  # pos 3 (gen 2)
    sib_slots[4] = {"f018_a": "bt_id", "f018_b": "ブラックタイド"}  # pos 5 (gen 2)
    sib_slots[6] = {"f018_a": "ss_id", "f018_b": "サンデーサイレンス"}  # pos 7
    sib_slots[7] = {"f018_a": "wind_id", "f018_b": "ウインドインハーヘア"}  # pos 8
    sib_slots[10] = {"f018_a": "ss_id", "f018_b": "サンデーサイレンス"}  # pos 11
    sib_slots[11] = {"f018_a": "wind_id", "f018_b": "ウインドインハーヘア"}  # pos 12
    sib_summary = summarize_pedigree_structure(unpack_pedigree(sib_slots))
    assert sib_summary.full_sibling_crosses == ["ディープインパクト×ブラックタイド (2x2)"]


def test_lineage_system_classifies_sunday_branches_and_bold_ruler() -> None:
    orfevre = lineage_module.build_lineage_system(
        {
            "stallion_id": "1120002294",
            "nearest_sys_id": "0101080201010201",
            "nearest_sys_name": "サンデーサイレンス",
            "nearest_depth": 2,
            "direct_branch_name": "ステイゴールド",
        }
    )
    assert orfevre.sub_system_name == "ステイゴールド系"
    assert orfevre.major_system_name == "サンデーサイレンス系"
    assert orfevre.major_system_code == "sunday_silence"

    sinister = lineage_module.build_lineage_system(
        {
            "stallion_id": "1140006423",
            "nearest_sys_id": "01010801030101",
            "nearest_sys_name": "エーピーインディ",
            "nearest_depth": 1,
            "direct_branch_name": "エーピーインディ",
        }
    )
    assert sinister.sub_system_name == "エーピーインディ系"
    assert sinister.major_system_name == "ボールドルーラー系"
    assert sinister.major_system_code == "bold_ruler"


def test_bloodline_scoreboard_ranks_with_hierarchical_nick_and_venue_aptitude(monkeypatch: pytest.MonkeyPatch) -> None:
    from jvdata_bridge_mcp.tools.bloodline import scoreboard as sb_module

    async def fake_lineage_fetch(
        _db: object, sql: str, _params: dict[str, object], **_kw: object
    ) -> list[dict[str, object]]:
        if sql == lineage_module._EXPAND_5GEN_SQL:
            return []
        return [
            {
                "stallion_id": "s1",
                "nearest_sys_id": "01010901011101",
                "nearest_sys_name": "キングカメハメハ",
                "nearest_depth": 1,
                "direct_branch_name": "ロードカナロア",
            },
            {
                "stallion_id": "b1",
                "nearest_sys_id": "010108020101020107",
                "nearest_sys_name": "ディープインパクト",
                "nearest_depth": 0,
                "direct_branch_name": None,
            },
            {
                "stallion_id": "b1_alt",
                "nearest_sys_id": "010108020101020103",
                "nearest_sys_name": "アグネスタキオン",
                "nearest_depth": 0,
                "direct_branch_name": None,
            },
            {
                "stallion_id": "s2",
                "nearest_sys_id": "01010803010701",
                "nearest_sys_name": "ストームキャット",
                "nearest_depth": 2,
                "direct_branch_name": None,
            },
            {
                "stallion_id": "b2",
                "nearest_sys_id": "010109010101",
                "nearest_sys_name": "ファピアノ",
                "nearest_depth": 2,
                "direct_branch_name": None,
            },
        ]

    async def fake_fetch(_db: object, sql: str, params: dict[str, object], **_kw: object) -> list[dict[str, object]]:
        if sql == sb_module._TARGET_SQL:
            return [
                {
                    "race_code": "2026121306050411",
                    "horse_number": 1,
                    "horse_id": "h1",
                    "horse_name": "ウマ1",
                    "race_date": "2026-12-13",
                    "venue_code": "06",
                    "distance_meters": 1200,
                    "track_code": "23",
                    "track_name": "ダート・右",
                    "pedigree_three_generations": [
                        {"f018_a": "s1", "f018_b": "父1"},
                        {"f018_a": "d1", "f018_b": "母1"},
                        {"f018_a": "ss", "f018_b": "SS"},
                        {"f018_a": "sd", "f018_b": "SD"},
                        {"f018_a": "b1", "f018_b": "母父1"},
                    ],
                },
                {
                    "race_code": "2026121306050411",
                    "horse_number": 2,
                    "horse_id": "h2",
                    "horse_name": "ウマ2",
                    "race_date": "2026-12-13",
                    "venue_code": "06",
                    "distance_meters": 1200,
                    "track_code": "23",
                    "track_name": "ダート・右",
                    "pedigree_three_generations": [
                        {"f018_a": "s2", "f018_b": "父2"},
                        {"f018_a": "d2", "f018_b": "母2"},
                        {"f018_a": "ss2", "f018_b": "SS2"},
                        {"f018_a": "sd2", "f018_b": "SD2"},
                        {"f018_a": "b2", "f018_b": "母父2"},
                    ],
                },
            ]
        if sql == sb_module._RELATIVE_SQL:
            return [
                {"horse_id": "h1", "sire_id": "s1", "bms_id": "b1"},
                {"horse_id": "rel1", "sire_id": "s1", "bms_id": "b1_alt"},  # 同大系統(サンデーサイレンス系)ニックス
                {"horse_id": "rel2", "sire_id": "s2", "bms_id": "b1"},
            ]
        if sql == sb_module._STATS_SQL:
            assert set(params["relative_horse_ids"]) >= {"rel1", "rel2"}
            return [
                {
                    "horse_id": "rel1",
                    "course_starts": 20,
                    "course_wins": 4,
                    "course_top3": 12,
                    "venue_starts": 10,
                    "venue_top3": 6,
                    "wet_starts": 5,
                    "wet_top3": 3,
                },
                {
                    "horse_id": "rel2",
                    "course_starts": 20,
                    "course_wins": 1,
                    "course_top3": 2,
                    "venue_starts": 8,
                    "venue_top3": 1,
                    "wet_starts": 5,
                    "wet_top3": 0,
                },
            ]
        return [{"win_rate": 0.0625, "top3_rate": 0.1875}]

    monkeypatch.setattr(lineage_module, "fetch_rows", fake_lineage_fetch)
    monkeypatch.setattr(sb_module, "fetch_rows", fake_fetch)
    out = asyncio.run(sb_module.build_bloodline_scoreboard_tool(object())("2026121306050411"))
    assert out.surface == "dirt"
    assert [item.horse_number for item in out.scoreboard] == [1, 2]
    top = out.scoreboard[0]
    assert top.sire_sub_system == "キングカメハメハ系"
    assert top.sire_major_system == "ミスタープロスペクター系"
    assert top.bms_major_system == "サンデーサイレンス系"
    assert top.sire_raw_top3_rate == 0.6
    assert top.sire_wet_top3_rate == 0.6
    assert top.nick_starts == 20
    assert top.nick_top3 == 12
    assert top.nick_lift is not None and top.nick_lift > 0
    assert top.sire_venue_starts == 10


def test_bloodline_form_profile_returns_deduplicated_runs_pci_and_aptitude(monkeypatch: pytest.MonkeyPatch) -> None:
    from jvdata_bridge_mcp.tools.bloodline import form_profile as fp_module

    async def fake_fetch(_db: object, sql: str, _params: dict[str, object], **_kw: object) -> list[dict[str, object]]:
        if sql == fp_module._SQL:
            return [
                {
                    "horse_number": 3,
                    "horse_id": "h3",
                    "horse_name": "テスト3",
                    "target_race_date": "2026-12-13",
                    "target_venue_code": "05",
                    "target_track_code": "11",
                    "target_track_name": "芝・左",
                    "pedigree_three_generations": [
                        {"f018_a": "s3", "f018_b": "父3"},
                        {"f018_a": "d3", "f018_b": "母3"},
                        {"f018_a": "x", "f018_b": "X"},
                        {"f018_a": "y", "f018_b": "Y"},
                        {"f018_a": "b3", "f018_b": "母父3"},
                    ],
                    "recent_race_code": "2026110105040111",
                    "race_date": "2026-11-01",
                    "racecourse_name": "東京",
                    "race_name": "テスト記念",
                    "finish_position": 2,
                    "elapsed_seconds": 118.0,
                    "time_difference_seconds": 0.1,
                    "is_final_result": True,
                    "result_status_code": "official",
                    "distance_meters": 2000,
                    "track_code": "11",
                    "track_name": "芝・左",
                    "track_condition": "良",
                    "last_three_furlongs_seconds": 33.5,
                    "running_style_code": "3",
                }
            ]
        if sql == fp_module._HORSE_APTITUDE_SQL:
            return [
                {
                    "surface": "turf",
                    "distance_band": "1401-1800",
                    "ground_group": "dry",
                    "starts": 4,
                    "wins": 2,
                    "top3_finishes": 3,
                }
            ]
        return [
            {
                "role": "sire",
                "surface": "turf",
                "distance_band": "1401-1800",
                "ground_group": "dry",
                "starts": 100,
                "wins": 12,
                "top3_finishes": 34,
            },
            {
                "role": "bms",
                "surface": "turf",
                "distance_band": "1401-1800",
                "ground_group": "dry",
                "starts": 80,
                "wins": 7,
                "top3_finishes": 22,
            },
        ]

    monkeypatch.setattr(fp_module, "fetch_rows", fake_fetch)
    out = asyncio.run(fp_module.build_bloodline_form_profile_tool(object())(3, "2026121306050411"))
    assert len(out.recent_runs) == 1
    assert out.recent_runs[0].running_style == "closer"
    assert out.recent_runs[0].pci == pytest.approx(58.1)
    assert out.horse_aptitude_summary[0].top3_rate == 0.75
    assert out.sire_progeny_aptitude[0].starts == 100
    assert out.bms_progeny_aptitude[0].starts == 80
