# 予想手順：シナリオ・出力・分析の役割

時系列境界・事実と推論の分離・二重加点禁止の規律は [予想規律](jvdata://knowledge/spec/procedures/forecast-discipline) を正本とする。

## シナリオ分析（Base & Alternative）

- **Base Scenario**: 取得したコースRPCI・逃げ先行候補・枠配置・当日の馬場と先行レース傾向から最も支持が多い展開枝を示し、その支持Fact・反証・未知を記録する。
- **Alternative Scenario**: Base枝の前提（例: スロー想定が競り合いで前傾化、または良馬場想定が降雨で悪化）が崩れた場合に出番が来る代替枝を検討する。
- 少頭数や逃げ候補数だけでペースを固定しない。ハイペースでの前残り枝、スローからの途中進出枝の両面を保持する。確率の検証根拠がない枝に恣意的な重み付けを作らず、位置分布モデル確率と手動シナリオを単一モデル値として合算しない。
- **穴馬の勝ち筋明示**: 評価するすべての穴馬（`☆` / `注`）には「どのシナリオ（ペース・馬場・位置取り・短縮/血統ショック）が起きたら好走できるのか」を必ず紐付ける。

---

## 分析の役割分担

大規模な検証や詳細分析を行う場合の責務分担は次の通り（単一エージェントでも同じ順序・情報遮断で逐次実行する）。

1. **Fact Collector**: `race_forecast_context` と不足セクションの専門ツールを市場遮断状態で一括収集する。
2. **Knowledge Reader**: `knowledge_list` / `knowledge_read`（または `read_resource`）で公開10 Resource から共通手順・基本知識および対象レース条件に合致する専門知識 Resource を確認し、URI・ハッシュ・根拠期間を記録する。
3. **Race Structure Analyst**: 市場を見ずに、コース世代・平均RPCI・枠・脚質分布・当日傾向から Base/Alternative シナリオと `Volatility` を構築する。
4. **Horse & Bloodline Evaluator**: 市場を見ずに、各馬の純粋能力・PCI適性・5代血統/系統/ニックス/条件替わり適性・調教（本追い切り）・騎手厩舎・支持/反証/未知を評価する。
5. **Counter Evidence Auditor**: 全主張について原Factとの整合・条件不一致・二重計上・未確認事項・最近の反証を点検し、独立評価を `archive/` に凍結する。
6. **Market & Bet Strategist**: 評価凍結後に初めて `odds_table` を取得し、`overround`・`market_win_share`・オッズ帯較正特性を比較して印とシナリオ別買い目を固定する。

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
    scenarios: []
    uncertainty: []
  ranking: []
  each_horse:
    support_fact_ids: []
    against_fact_ids: []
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
