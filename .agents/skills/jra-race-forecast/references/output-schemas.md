# Archive Forecast & Review Schemas

All race artifacts are written only under `archive/forecasts/<YYYYMMDD>/<race_code>/` via `scripts/forecast_ledger.py`, which injects `frozen_at` (or `recorded_at`), `kind`, and `content_sha256` and rejects overwrites of already-frozen files.

## 1. `01_evaluation.json` (Frozen Before `odds_table`)

```json
{
  "race_code": "2026121306050411",
  "race_date": "2026-12-13",
  "scheduled_start_at": "2026-12-13T15:25:00+09:00",
  "analysis_at": "2026-12-13T11:00:00+09:00",
  "timezone": "Asia/Tokyo",
  "revision_of": null,
  "knowledge_resources": [
    {
      "uri": "jvdata://knowledge/spec/knowledge/horse-evaluation",
      "content_sha256": "...",
      "ranking_effect": "Applied strong dirt sire prior to debut runner #5"
    }
  ],
  "current_entry_observations": {
    "confirmed_nonrunners": [],
    "jockey_changes": [],
    "weather_ground": "良"
  },
  "race_structure": {
    "expected_rpci_band": "45-48 (sustained_pace)",
    "base_scenario": "Moderate-to-fast front pressure with inner-frame advantage",
    "alternative_scenario": "Burnout at 3F allows mid-pack closers",
    "volatility": "medium",
    "tactical_branches": [
      {
        "branch_id": "contested_front_duel",
        "branch_role": "primary_structural_hypothesis",
        "anchor_horse_numbers": [2, 8],
        "projected_lap_regime": "sustained_pace",
        "favored_horse_numbers": [3, 11]
      },
      {
        "branch_id": "lone_lead_control",
        "branch_role": "counter_structural_hypothesis",
        "anchor_horse_numbers": [8],
        "projected_lap_regime": "balanced_pace",
        "favored_horse_numbers": [8, 4]
      }
    ],
    "counterfactual_audit": [
      "Checked inner leader #2 vs outer speed #8 trigger risk; #3 has 2/3 Top-3 under sustained RPCI <48."
    ]
  },
  "independent_ranking": [
    {
      "rank": 1,
      "horse_number": 3,
      "horse_id": "2022100003",
      "horse_name": "サンプルホース",
      "ability": "A",
      "fit_summary": "Same course/distance RPCI match + positive nick_lift",
      "branch_fit": {
        "contested_front_duel": "favored",
        "lone_lead_control": "neutral_close_dependent"
      },
      "support_fact_ids": ["jra-run:2026111506040310:2022100003"],
      "against_fact_ids": [],
      "unknown": ["Same-day body weight pending"],
      "comparison_limits": ["Sample size of nick_starts=28"]
    }
  ]
}
```

## 2. `02_bets.json` (Frozen After `01_evaluation.json` & Before Post Time)

`freeze-bets` automatically verifies and embeds `evaluation_sha256` matching the frozen `01_evaluation.json`.

```json
{
  "race_code": "2026121306050411",
  "analysis_at": "2026-12-13T15:05:00+09:00",
  "objective": "expected_value",
  "budget_yen": null,
  "market_snapshot": {
    "snapshot_at": "2026-12-13T15:02:00+09:00",
    "overround": 1.248,
    "favorite_odds": 2.4,
    "notes": "Independent rank 1 (#3) priced at 5th popularity (11.2)"
  },
  "marks": [
    {"mark": "◎", "horse_number": 3, "role": "value_axis"},
    {"mark": "○", "horse_number": 8, "role": "ability_anchor"},
    {"mark": "☆", "horse_number": 11, "role": "shortening_shock_longshot"}
  ],
  "top_pick_horse_number": 3,
  "selected_top3_horse_numbers": [3, 8, 11],
  "bets": [
    {
      "status": "conditional_candidate",
      "bet_type": "win",
      "combination": [3],
      "odds": 11.2,
      "stake_yen": null,
      "scenario": "base"
    },
    {
      "status": "conditional_candidate",
      "bet_type": "trio",
      "combination": [3, 8, 11],
      "odds": 42.5,
      "stake_yen": null,
      "scenario": "shortening_shock_longshot"
    }
  ]
}
```

## 3. `03_review.json` (Recorded Post-Race; Leaves Frozen Files Untouched)

```json
{
  "race_code": "2026121306050411",
  "race_date": "2026-12-13",
  "result_policy": "official",
  "actual_outcome": {
    "winner_horse_numbers": [3],
    "top3_horse_numbers": [3, 1, 8],
    "actual_rpci": 46.8,
    "actual_lap_regime": "sustained_pace",
    "final_furlong_deceleration_seconds": 0.4,
    "realized_branch_id": "contested_front_duel",
    "realized_branch_role": "primary_structural_hypothesis"
  },
  "evaluation_scores": {
    "top_pick_horse_number": 3,
    "selected_top3_horse_numbers": [3, 8, 11],
    "honmei_win": true,
    "winner_in_selected_top3": true,
    "selected_top3_in_actual_top3_count": 2,
    "settled_bets_available": false,
    "total_stake_yen": 0,
    "total_payout_yen": 0
  },
  "error_categories": [],
  "process_notes": "Sustained pace prediction matched 46.8 RPCI; #11 missed 3rd by 0.1s.",
  "candidate_hypotheses": [
    {
      "knowledge_id": "nakayama_t1600_inner_frame_rpci50",
      "title": "中山芝1600m外・中庸RPCIでの内枠先行有利",
      "status": "supported",
      "scope": {"venue": "中山", "surface": "turf", "distance": 1600},
      "observation": "Inner frame runner held 3rd in 50.4 RPCI band",
      "counterexamples_noted": []
    }
  ]
}
```
