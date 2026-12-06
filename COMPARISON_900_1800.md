# Mode1 Optimization: 900秒 vs 1800秒 比較レポート

## 📊 900秒実行結果（実測値）

### ✅ ソルバー結果
- **ステータス**: FEASIBLE (実行可能解を発見)
- **実行時間**: 900.01秒 (15.0分)
- **タイムアウト到達**: はい（900秒で自動停止）

### 📈 目的関数値
| 指標 | 値 |
|-----|---|
| Objective Value | 2,157,359 |
| Best Bound | 1,211,109 |
| **Optimality Gap** | **78.13%** |

### 🔍 モデル規模
| 項目 | 値 |
|-----|---|
| 変数数 | 167,162 |
| ブール変数 | 18,376 |
| 整数変数 | 171 |

### 💡 探索の進行度
| 指標 | 値 |
|-----|---|
| 枝刈り数 | 15,833,144 |
| 競合検出 | 4,071 |
| リスタート | 6,333,075 |
| LP反復 | 4,627,432 |
| 整数最適化 | 586,123,108 |

---

## 🎯 1800秒テスト実行方法

### 前提条件
- ✅ ソルバー設定: 1800秒（30分）タイムアウト
- ✅ 相対ギャップ制限: 3%
- ✅ ワーカー数: 10
- ✅ 入力ファイル: 同じデータセット

### 実行手順

1. **Mode1実行**
   ```bash
   cd /Users/aizawaharuka/Documents/GitHub/shift_tool
   uv run main.py
   ```

2. **モード選択**: `1` (当直・出勤配置)

3. **入力値**
   ```
   Year: 2026
   Month: 12
   Off days: 2.0
   ```

4. **ファイル選択**（ダイアログで以下を選択）
   - Staff conditions: `~/Downloads/real_inputs_dec/staff_2026_12.xlsx`
   - Hope list: `~/Downloads/real_inputs_dec/hope_2026_12.xlsx`
   - Previous shift: `~/Downloads/real_inputs_dec/prev_2026_11.xlsx`
   - Previous year December: `~/Downloads/real_inputs_dec/prevdec_2025_12.xlsx`
   - January shift: `~/Downloads/real_inputs_dec/shift_2026_01.xlsx`

5. **実行完了**
   - ログ生成先: `logs/shift_run_YYYYMMDD_HHMMSS.txt`
   - 実行時間: 最大30分（1800秒）

---

## 📋 期待される改善点

### 1. ソルバーステータス
- **現在（900秒）**: FEASIBLE (実行可能解)
- **予想（1800秒）**: OPTIMAL (最適解) への到達可能性が高い

### 2. 目的関数値の改善
- **現在**: 2,157,359
- **予想**: より低い値へ改善（15,833,144回の枝刈り継続）

### 3. 最適性ギャップの縮小
- **現在**: 78.13%
- **予想**: 相対ギャップ制限3%内での達成またはさらなる縮小

### 4. 探索の深化
| 指標 | 900秒 | 1800秒予想 |
|-----|------|---------|
| 枝刈り数 | 15,833,144 | さらに増加 |
| 競合検出 | 4,071 | 増加 |
| リスタート | 6,333,075 | 増加 |
| LP反復 | 4,627,432 | 増加 |

---

## 🔧 ソルバー設定（現在の1800秒設定）

```python
# optimizer/mode1/mode1.py:251
solver = cp_model.CpSolver()
solver.parameters.log_search_progress = True
solver.parameters.max_time_in_seconds = 1800  # 30分
solver.parameters.relative_gap_limit = 0.03   # 3%相対ギャップ
```

---

## 📊 比較テンプレート（1800秒実行後）

新しいログから以下を確認：

```
Solver Status: [OPTIMAL or FEASIBLE?]
  Objective: [値]
  Best Bound: [値]
  Gap: [%]
  Wall Time: [秒]
  Branches: [回数]
  Conflicts: [回数]
```

---

## 💡 解釈ガイド

### OPTIMAL に到達した場合
✅ 1800秒で最適性が証明された
- 本番運用で30分実行推奨
- スタッフシフトの品質最大化

### FEASIBLE に留まった場合
⚠️ 1800秒でもタイムアウト
- 相対ギャップ制限を調整検討
- 15分で十分な品質確認
- 追加時間のコスト・ベネフィット分析

### ギャップが著しく縮小した場合
📈 探索が効果的に進行
- ギャップ削減率から追加時間の価値評価

---

## 📌 次のステップ

1. **1800秒テスト実行**（20-30分）
2. **ログ確認**
3. **比較分析**
   ```bash
   # 新しいログファイルを手動確認
   tail -100 logs/shift_run_YYYYMMDD_HHMMSS.txt
   ```
4. **本番運用時の推奨タイムアウト決定**
   - 15分（900秒）維持 vs
   - 30分（1800秒）に延長

---

## 参考情報

**CP-SAT ソルバーについて**:
- 大規模な最適化問題では、時間をかけるほど解の品質が向上
- 本問題: 167,162変数、複雑な制約
- 枝刈り・競合検出による継続的な改善

**実運用でのポイント**:
- FEASIBLE解でも制約充足・実行可能
- OPTIMALは最良性の「証明」
- 15分 vs 30分の選択は、品質とリソースのトレード・オフ

