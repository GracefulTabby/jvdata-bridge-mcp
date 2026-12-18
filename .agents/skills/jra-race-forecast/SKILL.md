---
name: jra-race-forecast
description: >-
  Run end-to-end agentic JRA horse racing forecasts, pre-race updates, bet portfolio construction,
  post-race reviews, and archive hypothesis tracking using the connected jvdata-bridge-mcp tools.
  Use when the user asks to forecast or handicap a race (e.g., 競馬予想, レース予想, 買い目構築,
  血統分析予想), update a forecast right before post time, review a completed race (レース回顧,
  結果照合), or summarize accumulated review insights under archive/.
---

# JRA Agentic Race Forecast & Review Runbook

This skill executes leak-free, multi-hypothesis JRA race forecasting and post-race knowledge accumulation in this repository using `jvdata-bridge-mcp`.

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

## Mode A: Agentic Race Forecast (Strict Market-Blind Workflow)

**CRITICAL**: Never call `odds_table` during Phases 1 and 2. Freeze independent branch evaluations and contender rankings in `archive/` before viewing target-race odds.

### Phase 1: Market-Blind Evidence & Knowledge Collection

Run the following MCP calls in parallel (omitting `odds_table`):

1. `race_forecast_context(race_code=race_code, detail_level="compact")`
2. Load relevant MCP Knowledge Resources (`knowledge_list` then `knowledge_read` or `read_resource` if directly supported) from the 10 published resources:
   - **Core (every race)**: `forecast-discipline`, `horse-evaluation`, `race-structure`, `market-and-bets`, `scenario-and-output`, `course-encyclopedia`, `stallion-aptitude-atlas`.
   - **Condition-matched domain resources**: load `debut-and-young-horses` for debuts, maidens, and 2yo/early-3yo races; load `class-and-conditions` for 1-win to OP/Graded races, class-ups, handicaps, fillies-only/mixed switches, gelding transitions, and trainer layoff evaluations.
   - Record each `uri`, `content_sha256`, and `supporting_evidence_periods`.
3. Specialist tools as warranted by the race profile:
   - **Tactical Pace & Bias**: `simulate_race_scenarios(race_code=race_code)` (reads `tactical_tree` with gate neighbor geometry and 2–4 tactical branches), `race_pace_identify_beneficiaries(race_code=race_code)` (reads `course_baseline_rpci`, `sustained_pace_beneficiaries`, `closing_sprint_beneficiaries`, `front_pressure_risks`), `course_advantage_analyzer(race_code=race_code)`, `course_distance_insight(race_code=race_code)`, `course_frame_style_stats(race_code=race_code)`.
   - **Bloodline Depth**: `bloodline_scoreboard(race_code=race_code)`; for debuts, surface switches (`first_stored_jra_surface`), `>=400m` distance shifts, or key contenders, also call `bloodline_form_profile(horse_number=n, race_code=race_code)` and `bloodline_fetch_pedigree(horse_number=n, race_code=race_code)`.
   - **Training Separation**: `race_training_evaluation(race_code=race_code)` (exposes `breeze_count`, `sharp_breeze_count`, `volume_tier`, `has_facility_combo`, `best_breeze_4f_seconds`, and caps `light_only` zero-breeze runners at `C`).
   - **Model Benchmarks (Reference & Regime Split)**: Fetch `get_composite_analysis(race_code)` and `predict_race_probabilities(race_code)` (inspecting `pace_regime_diagnostics`: `historical_mean_pci`, `sustained_pace_quality` vs `closing_sprint_quality`, and `regime_tilt_direction`). Pass `allow_partial_speed=True` when NAR invaders or debuts lack speed-model rows (`partial`) so scored active runners return cleanly alongside `unscored_horse_numbers`. Keep model scores distinct from agent reasoning; never substitute model ranks for causal analysis.

### Phase 2: Agentic Multi-Hypothesis Evaluation & Devil's Advocate Audit

Choose the execution topology matching race complexity before freezing `01_evaluation.json`:

- **Topology A — Deep Multi-Subagent Debate Mode** (GI/GII/GIII/OP, `15+`-starter races, high front ambiguity `lead_uncertainty_index >= 0.80`, or flagship slates):
  Define 3 read-only specialist subagents via `define_subagent` with `EnableMCPTools=True` and `EnableWriteTools=False`, explicitly instructing each subagent **never** to call `odds_table` or query target-race results:
  1. `tactical-pace-strategist`: inspects `tactical_tree` (`gate_geometry`, `branches`), `race_pace_identify_beneficiaries`, `race_pace_jockey_tactics`, and `today_weather_observations` to build concrete Primary, Counter, and Tail tactical branches (gate-by-gate opening pressure, pinched inner speed, turf-start dirt outer run, 4C evolution).
  2. `ability-pedigree-evaluator`: inspects `predict_race_probabilities` (`pace_regime_diagnostics`), `bloodline_*`, `race_training_evaluation`, and `condition_shock_tags` to score each runner conditionally against every branch identified in `tactical_tree`.
  3. `counterfactual-auditor` (**Devil's Advocate**): answers every question in `tactical_tree.counterfactual_audit_questions`, audits `fact_id` double-counting, attacks consensus front-hold assumptions, verifies `light_only` / `-10kg` mare / inner dirt-switch kickback traps, and flags missing data before ranking synthesis.
  Invoke all three in parallel (or run `counterfactual-auditor` after the first two return their candidate claims), reconcile disagreements strictly on factual evidence, and construct `01_evaluation.json`.

- **Topology B — Fast Structured Agentic Loop Mode** (standard single-race handicaps/conditions or rapid multi-race triage):
  Execute the exact same 4 stages sequentially inside the primary agent without spawning subagents:
  1. **2A. Tactical Branch Construction (`race_structure` & `tactical_branches`)**: Start from `tactical_tree.branches` (`lone_lead_control`, `contested_front_duel`, `leaderless_tactical_shift`, `outer_sweep_or_makuri`), verify neighbor gate pressure (`pinched_rail_leader`, `outer_pressing_speed`, `turf_start_outer_advantage`), `distance_delta_meters`, `today_weather_observations` / `today_jockey_results` (avoiding double-counting overlapping `fact_id`s or over-weighting small same-day samples), and define explicit Primary / Counter / Tail branches without assigning uncalibrated synthetic branch probabilities.
  2. **2B. Branch-Conditional Runner Evaluation (`horses` & `branch_fit`)**:
     - Exclude confirmed AV nonrunners (`betting_eligible == false`) via `current_entry_observations`, and apply post-JC jockey/weight changes.
     - Match each contender's `pace_regime_diagnostics` (`sustained_pace_quality` vs `closing_sprint_quality`, `historical_mean_pci`), `condition_shock_tags` (`distance_shortening_400m_plus`, `prior_close_defeat_within_0.2s`, `class_up_dominant_prior_win`, gelding/female transitions, campaign layoff vs trainer win-rate tier), bloodline hierarchy priors (`stallion-aptitude-atlas`, 5-gen crosses, `nick_lift`), and workout separation (`has_facility_combo`, `sharp_breeze_count`, body-weight interaction) against **each** tactical branch (`lone_lead_control` vs `contested_front_duel` vs `tail`), identifying how any `☆`/`注` longshot wins under a specific branch.
  3. **2C. Devil's Advocate Counterfactual Audit (`counterfactual_audit`)**: Explicitly challenge the top 3 ranked horses by answering every item in `tactical_tree.counterfactual_audit_questions`, checking what gate/pace breakdown invalidates the #1 pick, confirming no single fact was counted in both past history and same-day summaries, and checking all hard disqualifiers (`light_only`, kickback exposure, unverified debut weight).
  4. **2D. Freeze `01_evaluation.json`** (before calling `odds_table`):
     ```bash
     python .agents/skills/jra-race-forecast/scripts/forecast_ledger.py freeze-eval --race-code <race_code> --input <eval_json_path>
     ```
     Confirm exit code 0 and record the frozen file path and `content_sha256`.

### Phase 3: Market Divergence Mapping & Scenario Bet Freeze

1. Call `odds_table(race_code=race_code, bet_type="win")` and relevant multi-horse bet types (`place`, `quinella`, `wide`, `trio`, specifying candidate `combinations` so `odds_table` computes `requested_synthetic_odds`, `flat_stake_min_return_ratio`, and `late_compression_torigami_risk`).
2. Compare the market's implied scenario against the frozen `tactical_branches` and `independent_rank`: identify whether odds heavily price only the Primary branch (e.g., an exposed inner front-runner at short odds) while leaving `contested_front_duel` or `tail` beneficiaries underpriced. Never modify `independent_rank` after viewing odds.
3. Construct marks (`◎`, `○`, `▲`, `☆`, `△`, `注`) and scenario-mapped ticket candidates (`portfolio_coverage`) aligned to the user's objective (`hit_rate` / `expected_value` / `payout` / `longshot`) and budget (`stake_yen: null` and `status: "conditional_candidate"` if unspecified). For equal-stake (`4–6` ticket) portfolios, cap single-axis (`◎`) concentration at `<=60%` using the `◎○▲` Quinella 3-Box core (expanding to `◎○▲☆` 4-Box in `15+`-starter standard races and `◎○-◎○▲-◎○▲☆△` 7-ticket Trio in open races), require `flat_stake_min_return_ratio >= 1.20` (`late_compression_torigami_risk == false`; target `>= 1.35x` buffer on 1st-fav Quinellas), and abstain (`0 JPY`) when compression/consensus removes value.
4. Freeze `02_bets.json` linked to `01_evaluation.json`:
   ```bash
   python .agents/skills/jra-race-forecast/scripts/forecast_ledger.py freeze-bets --race-code <race_code> --input <bets_json_path>
   ```
   Verify `evaluation_sha256` matches `01_evaluation.json`.

### Phase 4: Report to User

Present concisely:
- Race identification, analysis time, execution topology, Resource URIs/hashes/evidence periods, and frozen artifact paths under `archive/forecasts/`.
- Tactical Scenario Tree (Primary, Counter, and Tail branches with gate geometry, expected RPCI direction, 4C evolution, and counterfactual audit takeaways).
- Top contenders & branch-mapped longshots with `fact_id` support, `pace_regime_diagnostics`, bloodline/shock/training findings, counterevidence, and unknowns.
- Market-branch divergence & scenario-mapped bet construction.

---

## Mode B: Pre-Race Update (Late Weights, WF Ground, Odds Move)

1. Re-run `race_forecast_context` and `odds_table`, checking whether new `JC` rider changes or `WH` weights alter `pinched_rail_leader` pressure or tactical pace triggers.
2. **Body-Weight × Workout Guard**: Before downgrading a runner showing `+12kg` or more off a layoff (especially 2–3yo runners or `500kg+` dirt horses), verify `breeze_count >= 4` and `lap_profile == "accelerating"` / `sharp_breeze_count >= 1`; prioritize caution on `-10kg` or steeper drops in mares and lightweight runners.
3. **Never overwrite** initial `01_evaluation.json` or `02_bets.json`. Pass `--revision N` (`N = 1, 2, ...`) to `freeze-eval` and `freeze-bets`, recording `revision_of`, `revision_analysis_at`, `new_fact_ids`, and explicit change reasons.

---

## Mode C: Post-Race Review & Knowledge Accumulation

1. Read frozen `01_evaluation.json` and `02_bets.json` from `archive/forecasts/<YYYYMMDD>/<race_code>/` without modifying them.
2. Call `race_evidence_collector(race_code=race_code)` to obtain official/provisional-complete results, `laps.rpci`, `final_furlong_deceleration_seconds`, runner `pci`, and `payouts`.
3. Determine which pre-race tactical branch (`realized_branch_id`, `realized_branch_role`) actually unfolded from the actual corner call progression and `laps.rpci`, diagnose misses via the 8-category error taxonomy (`race_structure_error`, `pace_error`, `position_error`, `horse_ability_error`, `condition_error`, `market_error`, `bet_construction_error`, `random_event`), and extract structured `candidate_hypotheses`.
4. Record the review and aggregate insights:
   ```bash
   python .agents/skills/jra-race-forecast/scripts/forecast_ledger.py record-review --race-code <race_code> --input <review_json_path>
   python .agents/skills/jra-race-forecast/scripts/forecast_ledger.py summarize --format markdown
   ```
5. Review `tactical_branch_outcomes` and `hypothesis_aggregates` from `summarize`. Only propose promoting a hypothesis to tracked `src/jvdata_bridge_mcp/knowledge/spec/` when repeated independent race days or large-sample `sql_execute_custom_query` checks support it with explicit counterexamples and limits.

## Final Git Hygiene Check

Before finishing any forecast or review session, confirm no artifacts under `archive/` entered Git tracking:
```bash
git status --short
git ls-files archive
```
