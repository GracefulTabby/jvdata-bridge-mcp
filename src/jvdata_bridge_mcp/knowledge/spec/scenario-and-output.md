# 予想手順：シナリオ・出力・分析の役割

時系列境界・事実と推論の分離・二重加点禁止の規律は [予想規律](jvdata://knowledge/spec/procedures/forecast-discipline) を正本とする。

## シナリオ分析（戦術分岐ツリーと仮説検証）

- **Primary / Counter Tactical Branches**: `simulate_race_scenarios`（および `race_forecast_context` の `sections.positions.tactical_tree`）が出力する枠並びの内外先行圧・距離伸縮・過去 `PCI` / `RPCI` 帯実績を踏まえ、**誰が主導権を取るか→RPCIの方向→4角隊列→恩恵・崩壊馬**まで繋がる構造的本線枝（例: 単騎前残り枝 `lone_lead_control` vs 先行競り合い消耗枝 `contested_front_duel`）を構築し、各枝の支持Fact・トリガー・反証・未知を記録する。
- **Tail Volatility Branches**: `lead_uncertainty_index` が高い場合の逃げ不在スロー/奇襲枝（`leaderless_tactical_shift`）や、向正面・3角マクリ実績馬がいる場合の捲り介入枝（`outer_sweep_or_makuri`）を保持する。
- 少頭数や逃げ候補数だけでペースを固定しない。確率の検証根拠がない展開枝に恣意的な発生確率を捏造せず、位置分布モデル確率と定性的戦術仮説を単一モデル値として合算しない。
- **ラップ帯別能力診断との連動**: `predict_race_probabilities` の `pace_regime_diagnostics`（`historical_mean_pci`、`sustained_pace_quality` vs `closing_sprint_quality`、`regime_tilt_direction`）および `race_pace_identify_beneficiaries` の帯別恩恵・先行リスク候補を用いて、各馬の評価を「どの展開枝で浮上し、どの枝で沈むか」に分解して検証する。
- **穴馬の勝ち筋明示**: 評価するすべての穴馬（`☆` / `注`）には「どの展開枝（ペース・馬場・位置取り・短縮/血統ショック）が起きたら好走できるのか」を必ず紐付ける。

---

## エージェンティック分析の役割分担（多視点仮説・反証ループ）

重賞・多頭数戦・難解レースでは専門サブエージェントによる独立合議を、単発の条件戦や直前更新では単一エージェント内の構造化ループとして、次の責務を市場遮断状態で順に実行する。

1. **Fact Collector**: `race_forecast_context` と不足セクションの専門ツールを市場遮断状態で一括収集する。
2. **Knowledge Reader**: `knowledge_list` / `knowledge_read`（または `read_resource`）で公開10 Resource から共通手順・基本知識および対象レース条件に合致する専門知識 Resource を確認し、URI・ハッシュ・根拠期間を記録する。
3. **Tactical Pace Strategist**: 市場を見ずに、`tactical_tree`（枠順内外先行圧・`is_turf_start_dirt`）・コース平均RPCI・当日馬場と先行レース傾向から Primary / Counter / Tail の展開枝とトリガーを構築する。
4. **Ability & Bloodline Evaluator**: 市場を見ずに、`pace_regime_diagnostics`（持続戦 vs 瞬発戦品質）・5代血統/系統/ニックス・調教（坂路+ウッド併用・終い鋭伸本数）・条件ショックを展開枝ごとに条件付き評価する。
5. **Devil's Advocate (Counter Evidence Auditor)**: `tactical_tree.counterfactual_audit_questions` に正面から回答し、上位評価馬の包まれ・砂被り・展開崩壊トリガー、原Factとの整合、二重計上、軽め調教や極端な馬体重減リスクを意図的に反証点検してから独立評価を `archive/` に凍結する。
6. **Market & Bet Strategist**: 評価凍結後に初めて `odds_table` を取得し、オッズが織り込んでいる展開枝と過小評価された対抗枝の歪みを比較して印とシナリオ別買い目を固定する。

---

## レース直前更新の運用

ユーザーから直前情報（確定馬体重、最新WF天候馬場、AV/JC通知、直前オッズ）の反映を求められた場合:
1. 初回凍結版のファイルは一切書き換えず、改訂版（`01_evaluation_revN.json` / `02_bets_revN.json`）として別ファイルに保存する。
2. 元版の `content_sha256`、`revision_analysis_at`、追加された `new_fact_ids`（および経過秒数と取得範囲制限）、順位・印・買い目の変更理由を明記する。
3. 確認済み非出走馬は買い目から除外し、独立した既往証拠と現在状態の観測を混同しない。

---

## 標準予想出力スキーマ

```yaml
forecast:
  race_code: null
  race_date: null
  scheduled_start_at: null
  timezone: Asia/Tokyo
  analysis_at: null
  revision_of: null
  knowledge_resources: []  # uri, content_sha256, supporting_evidence_periods, ranking_effect
  current_entry_observations: null
  current_observation_coverage: null
  race_structure:
    expected_rpci_band: null
    tactical_branches: []
    counterfactual_audit: []
    uncertainty: []
  ranking: []
  each_horse:
    support_fact_ids: []
    against_fact_ids: []
    branch_fit: {}
    unknown: []
    comparison_limits: []
    bloodline_notes: null
    lap_and_shock_notes: null
  horse_evaluation_frozen_at: null
  horse_evaluation_sha256: null
  market:
    status: not_queried
    snapshot_at: null
    overround: null
    availability_confirmed: false
  bets:
    status: not_constructed
    objective: null
    budget: null
    combinations: []
    stakes: []
    bets_frozen_at: null
```

順位（馬評価）と印・賭け金（馬券戦略）は別フィールドに保持し、未確認の市場や未指定予算を評価済みに見せない。
