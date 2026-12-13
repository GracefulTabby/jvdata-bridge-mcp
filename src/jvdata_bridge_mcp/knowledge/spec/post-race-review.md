# 予想手順：レース後レビュー・知識管理

時系列境界・事実と推論の分離の規律は [予想規律](jvdata://knowledge/spec/procedures/forecast-discipline) を正本とする。結果照合は結果閲覧前に `archive/` へ凍結保存した初期予想・買い目のみを対象とする。

## レース後レビューと8分類エラー診断

`race_evidence_collector(race_code)` で確定ラップ（`rpci`, `lap_regime`, `final_furlong_deceleration_seconds`）、各馬の確定着順・走破時計・`pci`・通過順位、および公式払戻を取得し、単なる「的中／不的中」ではなく判断プロセスを分解評価する。

- **当たり・判断不良の例**: 根拠が弱いまま穴馬が展開の紛れや他馬のアクシデントで好走した場合は成功例としてルール化しない。
- **外れ・判断良好の例**: 想定した構造・適性が機能し、出典付き観察に基づく不利や僅差の並びで外れた場合は安易に手法を否定しない。出遅れ・不利・故障を原因とするには出典付き観察が必要であり、着順や中止結果だけで原因を作らない。

```text
エラー診断分類:
- race_structure_error   : コース特性・馬場・展開の大枠誤認
- pace_error             : 前半ペース・RPCI帯・逃げ先行圧の見誤り
- position_error         : 発馬・通過位置取りの誤認
- horse_ability_error    : 純粋能力・相手レベルの過大/過小評価
- condition_error        : 血統適性・距離/材質替わり・間隔ショック・馬体重・調教の誤認
- market_error           : 市場支持・オッズ帯信頼度・過剰人気の見誤り
- bet_construction_error : 馬順位は妥当だが券種・軸・点数・資金配分の構成ミス
- random_event           : 出典付きで確認できる発走後の不利・アクシデント等
```

---

## 結果照合と採点規律

| 採点項目 | 条件と厳守ルール |
|---|---|
| 馬順位精度（標本数・本命勝率・勝馬の上位3頭内率・選択3頭の平均3着内頭数） | 凍結済み初期順位と公式完走着順から計算（公式同着は全該当馬を含む）。結果後に知った取消は別記録し分母を書き換えない |
| 確率較正 | 結果前に明示した事象の確率のみ採点。位置モデル分布を勝率と混同しない |
| 回収率（ROI） | 券種・組合せ・金額を結果前に凍結し、公式払戻と照合できる場合のみ算出 |
| 事前市場価値 | 発走前に取得した適格オッズと同定義の事象確率に基づく評価のみ有効。最終オッズから遡及再計算しない |

結果閲覧後に判明した過去傾向や当日の他レース結果を使って、初期予想の説明や順位を書き換えてはならない。改訂履歴や訂正は `03_review.json` への追記として保持する。

---

## 知識の蓄積とResource昇格プロトコル

個別レースの出力とレビュー記録は Git 管理外の `archive/forecasts/<YYYYMMDD>/<race_code>/` に構造化保存する。

1. `01_evaluation.json`: 市場照合前に凍結保存した独立馬評価・構造評価（`content_sha256` 付き）。
2. `02_bets.json`: 発走前に凍結保存した市場比較・印・買い目（`evaluation_sha256` 紐付け必須）。
3. `03_review.json`: レース確定後に記録する照合結果・8分類エラー・血統/ラップ/ショック仮説の成否・`candidate_hypotheses`。

**知識昇格のルール**:
- 1レースや少数の結果だけで公開Resourceを書き換えない。
- 蓄積した `candidate_hypotheses`（または `sql_execute_custom_query` による大規模過去データ検証）から、同じ構造的発見・誤りパターンが複数開催日・十分な標本数で再現され、反例・適用限界・比較定義を整理できたものだけを、開発者の承認のもと `manifest.json` の `supporting_evidence_periods` を添えて公開Resourceへ昇格させる。

### Knowledge Record 標準形

```yaml
knowledge_id: null
title: null
kind: hypothesis  # hypothesis / rule / procedure
status: experimental  # experimental / candidate / published
resource_uri: null
resource_content_sha256: null
evidence_period:
  start: null
  end: null
  sample_size: null
  independent_days: null
comparison_definition: null
scope:
  racecourse: null
  surface: null
  distance: null
  class: null
  condition: null
trigger: null
observation: null
interpretation: null
positive_effect: null
negative_effect: null
exceptions: []
counterexamples: []
applicability_limits: []
confidence: unassessed
last_validated_at: null
```

---

## ナレッジ寿命と競合解消

- **寿命基準**: コース形状は確認済み改修世代、長期傾向・ニックス・条件替わり統計は参照期間と選択偏りの再点検、開催/当日傾向は当日の完了標本と天候馬場変化への追従を前提とし、固定TTLだけで信頼度を決めない。
- **競合解消**: 複数の知識・指標が競合する場合は「新しい資料」を無条件優先せず、対象条件の一致度・標本数・独立開催日数・反例・二重加点の有無を比較し、両立不能な枝が残る場合は別シナリオとして不確実性を保持する。
- **公開と成果物の分離**: 個別レースの予想・スナップショット・照合スコア・レビューノートは `archive/` に限定し、公開ResourceおよびTrackedコード・テストへ混入させない。
