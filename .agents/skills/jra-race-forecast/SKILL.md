---
name: jra-race-forecast
description: >-
  Run end-to-end JRA horse racing forecasts, pre-race updates, bet portfolio construction,
  post-race reviews, and archive hypothesis tracking using the connected jvdata-bridge-mcp tools.
  Use when the user asks to forecast or handicap a race (e.g., 競馬予想, レース予想, 買い目構築,
  血統分析予想), update a forecast right before post time, review a completed race (レース回顧,
  結果照合), or summarize accumulated review insights under archive/.
---

# JRA Race Forecast & Review Runbook

This skill executes leak-free, theory-grounded JRA race forecasting and post-race knowledge accumulation in this repository using `jvdata-bridge-mcp`.

## Pre-Flight (All Modes)

1. **Resolve the 16-digit `race_code`**:
   - If the user did not supply a 16-digit `race_code`, call `search_races` (with date, venue, or race name) and confirm the exact `race_code`, `race_date`, `scheduled_start_at`, and `Asia/Tokyo` analysis time.
   - Only forecast upcoming races (or completed races strictly in **Mode C: Post-Race Review**). Do not run historical point-in-time replay.
2. **Initialize and verify git-ignored `archive/`**:
   ```bash
   python .agents/skills/jra-race-forecast/scripts/forecast_ledger.py ensure-archive
   git ls-files archive
   ```
   Verify `gitignore_ok` is `true` and `git ls-files archive` outputs nothing.

---

## Mode A: New Race Forecast (Strict Market-Blind Workflow)

**CRITICAL**: Never call `odds_table` during Phases 1 and 2. Freeze independent horse and race evaluations in `archive/` before viewing target-race odds.

### Phase 1: Market-Blind Evidence & Knowledge Collection

Run the following MCP calls in parallel (omitting `odds_table`):

1. `race_forecast_context(race_code=race_code, detail_level="compact")`
2. Load relevant MCP Knowledge Resources (`knowledge_list` then `knowledge_read` or `read_resource` if directly supported) from the 10 published resources:
   - **Core (every race)**: `forecast-discipline`, `horse-evaluation`, `race-structure`, `market-and-bets`, `scenario-and-output`, `course-encyclopedia`, `stallion-aptitude-atlas`.
   - **Condition-matched domain resources**: load `debut-and-young-horses` for debuts, maidens, and 2yo/early-3yo races; load `class-and-conditions` for 1-win to OP/Graded races, class-ups, handicaps, fillies-only/mixed switches, gelding transitions, and trainer layoff evaluations.
   - Record each `uri`, `content_sha256`, and `supporting_evidence_periods`.
3. Specialist tools as warranted by the race profile:
   - **Course & Bias**: `course_advantage_analyzer(race_code=race_code)`, `course_distance_insight(race_code=race_code)`, `course_frame_style_stats(race_code=race_code)`
   - **Bloodline Depth**: `bloodline_scoreboard(race_code=race_code)`; for debuts, surface switches (`first_stored_jra_surface`), >=400m distance shifts, or key contenders, also call `bloodline_form_profile(horse_number=n, race_code=race_code)` and `bloodline_fetch_pedigree(horse_number=n, race_code=race_code)`.
   - **Training Separation**: `race_training_evaluation(race_code=race_code)` (exposes `breeze_count`, `sharp_breeze_count`, `volume_tier`, `has_facility_combo`, `best_breeze_4f_seconds`, and caps `light_only` zero-breeze runners at `C`).
   - **Model Benchmarks (Optional Reference Only)**: When `model_availability` indicates readiness, fetch `get_composite_analysis(race_code)` and `predict_race_probabilities(race_code)`. When NAR invaders or debuts lack speed-model rows (`partial`), pass `allow_partial_speed=True` so scored active runners return cleanly alongside `unscored_horse_numbers`. Keep model scores distinct from agent reasoning; never substitute model ranks for causal analysis.

### Phase 2: Structure & Horse Evaluation Freeze

1. **Race Structure (`race_structure`)**:
   - Combine `course-encyclopedia` baselines, `average_rpci`, `average_final_furlong_deceleration_seconds`, prior escaper count (`0` no-escaper slow shift / `1` lone-escaper dirt mid-long edge / `4+` pace war vs dirt sprint `<=1400m` stalker takeover), field size (`<=10` small-field front-3 jump vs `15+` full-gate variance), `ground_comparison` (noting turf slowing vs dirt speeding up on wet ground), `by_frame_zone`, `positions`, and `today_weather_observations` / `today_jockey_results` (watching out for small same-day samples and double-counting overlapping `fact_id`s).
   - Define at least one Base Scenario and one Alternative Scenario (especially how any `☆`/`注` longshot can win, and always include a slow front-hold alternative when `leader_uncertainty >= 0.85` or `starters <= 10`).
2. **Per-Horse Evaluation (`horses`)**:
   - Inspect `current_entry_observations`: exclude confirmed AV nonrunners (`betting_eligible == false`) from active contender bets, and use post-JC jockey/weight. Note unknown-timestamp changes separately.
   - For debuts and 2yo/early-3yo maidens, evaluate `entries_list` (`birth_date` month vs season, `breeder_name` turf/dirt asymmetry, `auction_price_yen` `40M–79.99M` sweet spot vs `>=80M` dirt debut trap), `has_facility_combo` (slope + woodchip breezes), debut frame, and body weight per `debut-and-young-horses`.
   - Weight bloodline priors conditionally: high prior weight for debuts, surface switches, huge distance shifts, and wet-track unknowns via `stallion-aptitude-atlas`, `sire_major_system`/`sire_sub_system`, 5-gen crosses & `mating_structure` (`outcross` vs `linebreeding`/`close_inbreeding`), `nick_shrunk_top3_rate`/`nick_lift`, `sire_venue_shrunk_top3_rate`, and `sire_transition_aptitude`; use `sire_major_system × bms_major_system` fallback for small-sample (`n < 30`) young/foreign sires, and attenuate bloodline weight when `>=3–5` same-surface-distance individual runs exist.
   - Match each runner's past `pci`/`rpci`/`final_furlong_deceleration_seconds` and `last_three_furlongs_rank` against expected target RPCI (account for turf slow-pace `RPCI >= 53` forward Top-3 retention, dirt high-pace `RPCI < 45.5` forward `4th–8th` rebounds, dirt `last_three_furlongs_rank == 1` undervaluation vs turf overbetting, and `distance_shortening_400m_plus` from closers).
   - Inspect `condition_shock_tags` (`distance_shortening_400m_plus`, `prior_close_defeat_within_0.2s`, `surface_switch_turf_to_dirt`, `class_up_dominant_prior_win` [turf edge vs dirt class wall], `mixed_sex_to_female_only`, `female_only_to_mixed_sex`, `first_run_after_gelding` [fade], `second_or_third_run_after_gelding` [rebound], `mixed_age_3yo_vs_older` [noting turf graded overbet counterexample], `retained_apprentice_allowance`, `east_to_west_expedition`, `west_to_east_expedition`), `meeting_day`, `starts_in_current_campaign` × trainer win-rate tier (elite trainers firing fresh off `>140d` layoffs vs lower-tier trainers needing run #2), handicap weight brackets, graded-stakes prep/age cliffs, absolute body size (`<440kg` dirt penalty vs `>=510kg` dirt power), and the **body-weight change × age/sex × workout `volume_tier` interaction**.
   - Record `support_fact_ids`, `against_fact_ids`, `unknown`, `comparison_limits`, and market-free `independent_rank` for every contender.
3. **Freeze `01_evaluation.json`**:
   - Format payload per [output-schemas.md](./references/output-schemas.md) and freeze it **before calling `odds_table`**:
     ```bash
     python .agents/skills/jra-race-forecast/scripts/forecast_ledger.py freeze-eval --race-code <race_code> --input <eval_json_path>
     ```
   - Verify the command exits 0 and prints the frozen file path and `content_sha256`.

### Phase 3: Market Comparison & Scenario Bet Freeze

1. Now call `odds_table(race_code=race_code, bet_type="win")` and relevant multi-horse bet types (`place`, `quinella`, `wide`, `trio`, specifying `combinations` for candidate tickets so `odds_table` computes `requested_synthetic_odds`, `flat_stake_min_return_ratio`, and `late_compression_torigami_risk`).
2. Compare `independent_rank` against `market_win_share`, `overround`, field size (`<=10` / `11–14` / `15+`), and 1st-favorite win-odds regime (`< 2.2` chalk pass or midshot-top1 Exacta `1->2,3,4` vs `>= 2.2` multi-axis `◎○▲` 3-Box core, expanding to `◎○▲☆` 4-Box in `15+`-starter standard races and `◎○-◎○▲-◎○▲☆△` 7-ticket Trio in open races; `3.0–3.9` favors grounded 7–9th pop; `>= 4.0` favors 4–6th pop; avoid ungrounded 10th+ pop).
3. Construct marks (`◎`, `○`, `▲`, `☆`, `△`, `注`) and scenario-mapped ticket candidates (`portfolio_coverage`) respecting user objective (`hit_rate` / `expected_value` / `payout` / `longshot`) and budget (keep `stake: null` and `status: "conditional_candidate"` if budget was not given). For equal-stake (`4–6` ticket) portfolios, cap single-axis (`◎`) concentration at `<=60%` of tickets using the `◎○▲` Quinella 3-Box core, require `flat_stake_min_return_ratio >= 1.20` (`late_compression_torigami_risk == false`; target `>= 1.35x` total-ticket buffer on 1st-fav Quinellas), and abstain (`0 JPY`) when small-field consensus or low payouts cannot clear the buffer without adding ungrounded longshots.
4. Freeze `02_bets.json` linked to the frozen evaluation SHA-256:
   ```bash
   python .agents/skills/jra-race-forecast/scripts/forecast_ledger.py freeze-bets --race-code <race_code> --input <bets_json_path>
   ```
   Verify `evaluation_sha256` in the output matches `01_evaluation.json`.

### Phase 4: Report to User

Present concisely:
- Race identification, analysis time, Resource URIs/hashes/evidence periods used, and frozen artifact paths under `archive/forecasts/`.
- Expected pace/RPCI & frame/ground structure (Base & Alternative scenarios).
- Top contenders & longshot scenarios with key `fact_id` support, bloodline/lap/shock findings, counterevidence, and unknowns.
- Market comparison & scenario-mapped bet construction (never adjusting the frozen horse ranking post-odds).

---

## Mode B: Pre-Race Update (Late Weights, WF Ground, Odds Move)

1. Re-run `race_forecast_context` and `odds_table`.
2. **Body-Weight × Workout Guard**: Before downgrading or dropping a runner showing `+12kg` or more off a layoff (especially 2–3yo runners or `500kg+` dirt horses), verify `breeze_count >= 4` and `lap_profile == "accelerating"` / `sharp_breeze_count >= 1`; treat well-worked gains as growth/readiness rather than under-conditioning, while prioritizing caution on `-10kg` or steeper drops in mares and lightweight runners.
3. **Never overwrite** initial `01_evaluation.json` or `02_bets.json`. Pass `--revision N` (where `N = 1, 2, ...`) to `freeze-eval` and `freeze-bets`, including `revision_of`, `revision_analysis_at`, `new_fact_ids`, and explicit change reasons.

---

## Mode C: Post-Race Review & Knowledge Accumulation

1. Read frozen `01_evaluation.json` and `02_bets.json` from `archive/forecasts/<YYYYMMDD>/<race_code>/` without modifying them.
2. Call `race_evidence_collector(race_code=race_code)` to obtain official/provisional-complete results, `laps.rpci`, `final_furlong_deceleration_seconds`, runner `pci`, and `payouts`.
3. Diagnose outcomes using the 8-category error taxonomy (`race_structure_error`, `pace_error`, `position_error`, `horse_ability_error`, `condition_error`, `market_error`, `bet_construction_error`, `random_event`), score frozen rankings/stakes, and extract structured `candidate_hypotheses` (see [output-schemas.md](./references/output-schemas.md)).
4. Record the review and aggregate insights:
   ```bash
   python .agents/skills/jra-race-forecast/scripts/forecast_ledger.py record-review --race-code <race_code> --input <review_json_path>
   python .agents/skills/jra-race-forecast/scripts/forecast_ledger.py summarize --format markdown
   ```
5. Review `hypothesis_aggregates` from `summarize`. Only propose promoting a hypothesis to tracked `src/jvdata_bridge_mcp/knowledge/spec/` when repeated independent race days or large-sample `sql_execute_custom_query` checks support it with explicit counterexamples and limits.

## Final Git Hygiene Check

Before finishing any forecast or review session, confirm no artifacts under `archive/` entered Git tracking:
```bash
git status --short
git ls-files archive
```
