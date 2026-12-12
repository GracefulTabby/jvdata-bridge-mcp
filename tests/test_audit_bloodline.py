"""同名祖先の区別、自己実績除外、母系のゼロ標本を検証する。"""

import asyncio
import json

import pytest

from jvdata_bridge_mcp.tools.bloodline import distance_bias as module


def test_family_evidence_uses_stable_parent_ids_and_excludes_target(monkeypatch: pytest.MonkeyPatch) -> None:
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
    rows = asyncio.run(module.build_bloodline_distance_bias_tool(object())("r")).biases
    sire, dam = rows
    assert sire.raw_win_rate == 0.2
    assert sire.shrunk_win_rate == pytest.approx(4 / 30)
    assert sire.sample_horses == 1 and sire.target_excluded
    assert dam.starts == 0 and dam.raw_win_rate is None and dam.shrunk_win_rate is None
    assert dam.raw_top3_rate is None and dam.shrunk_top3_rate is None
    assert sire.ancestor_breeding_id != dam.ancestor_breeding_id
    assert sire.raw_top3_rate == pytest.approx(0.4)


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
    assert len(out.pedigrees) == 14


def test_bloodline_scoreboard_ranks_by_shrunk_sire_and_bms_aptitude(monkeypatch: pytest.MonkeyPatch) -> None:
    from jvdata_bridge_mcp.tools.bloodline import scoreboard as sb_module

    async def fake_fetch(_db: object, sql: str, params: dict[str, object], **_kw: object) -> list[dict[str, object]]:
        if sql == sb_module._TARGET_SQL:
            return [
                {
                    "race_code": "2026121306050411",
                    "horse_number": 1,
                    "horse_id": "h1",
                    "horse_name": "ウマ1",
                    "race_date": "2026-12-13",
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
                {"horse_id": "rel1", "sire_id": "s1", "bms_id": "b2"},
                {"horse_id": "rel2", "sire_id": "s2", "bms_id": "b1"},
            ]
        if sql == sb_module._STATS_SQL:
            links = json.loads(str(params["links"]))
            assert all(not (x["family_key"].startswith("h1:") and x["horse_id"] == "h1") for x in links)
            return [
                {
                    "family_key": "h1:sire:s1",
                    "course_starts": 20,
                    "course_sample_horses": 10,
                    "course_wins": 4,
                    "course_top3": 10,
                    "wet_starts": 5,
                    "wet_top3": 3,
                },
                {
                    "family_key": "h2:sire:s2",
                    "course_starts": 20,
                    "course_sample_horses": 10,
                    "course_wins": 1,
                    "course_top3": 2,
                    "wet_starts": 5,
                    "wet_top3": 0,
                },
            ]
        return [{"win_rate": 0.0625, "top3_rate": 0.1875}]

    monkeypatch.setattr(sb_module, "fetch_rows", fake_fetch)
    out = asyncio.run(sb_module.build_bloodline_scoreboard_tool(object())("2026121306050411"))
    assert out.surface == "dirt"
    assert [item.horse_number for item in out.scoreboard] == [1, 2]
    assert out.scoreboard[0].sire_raw_top3_rate == 0.5
    assert out.scoreboard[0].sire_wet_top3_rate == 0.6


def test_bloodline_form_profile_returns_deduplicated_runs_and_aptitude(monkeypatch: pytest.MonkeyPatch) -> None:
    from jvdata_bridge_mcp.tools.bloodline import form_profile as fp_module

    async def fake_fetch(_db: object, sql: str, _params: dict[str, object], **_kw: object) -> list[dict[str, object]]:
        if sql == fp_module._SQL:
            return [
                {
                    "horse_number": 3,
                    "horse_id": "h3",
                    "horse_name": "テスト3",
                    "target_race_date": "2026-12-13",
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
                    "time_difference_seconds": 0.1,
                    "is_final_result": True,
                    "result_status_code": "official",
                    "distance_meters": 1600,
                    "track_code": "11",
                    "track_name": "芝・左",
                    "track_condition": "良",
                    "last_three_furlongs_seconds": 33.4,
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
    assert out.horse_aptitude_summary[0].top3_rate == 0.75
    assert out.sire_progeny_aptitude[0].starts == 100
    assert out.bms_progeny_aptitude[0].starts == 80
