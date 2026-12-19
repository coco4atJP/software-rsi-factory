# 製品変更のリスク等級

`cycle` は製品の不具合を再現し、変更後の検査と設定済みのレビューに通った候補を等級評価します。対象は**修正を統合するリスク**です。報告を受けた時点の重要度・脅威度や、工場全体の異常を検出する[低頻度監査](audit.md)とは別の判定です。

## 判定順

1. 制御側が、検証した Git 差分から変更ファイル数、追加行数、削除行数、差分のバイト数、機微な操作を示す語の有無、集計できない差分の有無、レビュー実施の有無を集計します。等級判定用のモデルに送信する製品情報はこの7項目だけです。パス、コード、報告、メモ、ログ、コミット ID は含めません。
2. モデル接続時は最初に Decision Model を1回呼びます。明示的な `unknown` が返った場合だけ、設定された監査用 LLM に同じ集計値を渡して1回判定します。両者とも `unknown` の場合や、`unknown` で監査用 LLM が未設定の場合は統合しません。
3. 設定不備、形式不正、通信失敗、明示的な `unknown` 以外の低信頼度回答（0.5未満）では、次のモデルやオフライン判定に切り替えません。アダプターの終了コードは設定不備が20、通信失敗が21、回答不正が22です。通信失敗とタイムアウトは再試行の対象です。
4. 最終等級はモデル判定と下表の基準のうち高い方です。モデル未設定時は表の基準だけを使います。

| 基準 | 等級の下限 |
| --- | --- |
| 認証・決済・権限・削除等の語が変更行または対象パスに含まれる、差分を集計できない、4ファイル以上、追加削除合計128行以上、差分16 KiB以上のどれか | high |
| 上記に該当せず、レビュー済みで1ファイルかつ追加削除合計8行以下 | low |
| その他 | medium |

これらは初期の運用基準です。語の検出には英数字の単語単位で[固定リスト](../src/core/delivery/audit.rs)を使います。差分の意味や副作用を完全に把握できる保証はありません。機能の正しさは検証担当とレビュー担当が別途確認します。

## 承認と再検査

`cycle-status` の `jobs[].receipt.grade` と `grade_source` で最終等級と判定経路を確認できます。経路は `decision`、`fallback`、`offline` のいずれかです。最終判断が `unknown` の場合は監視への提出前に停止し、その巡回の `delivery` に記録します。

- `low` と `medium` も[監視の採用判定](monitor.md)を通ります。監視の拒否は等級や承認で変更できません。
- `high` と `critical` は `auto_product = true` でも人の個別承認が必要です。管理者は候補の内容を確認し、対象の `receipt.digest` を制御ディレクトリの `approval` に書きます。許可はローカルの統合ブランチだけが対象です。
- 次の巡回ではテスト、レビュー、等級、監視を再確認します。対象の差分や等級、判定経路等が変わるとダイジェストも変わります。旧承認は使えません。適用後は管理者が承認ファイルを外してください。
- 独立監査は統合記録と試行記録の等級・判定経路を照合し、高リスク統合に承認記録がない場合は停止します。等級機能導入前の記録は両方に等級がない場合に限り従来の整合性検査を適用します。監査の `--interval` は1〜120秒で、許可の寿命は最長121秒です。処理時間と再実行の余裕を確保するため、常駐時は既定の60秒を推奨します。

## 接続

[製品設定](delivery.md)の `delivery.json` に次の項目を追加します。オフラインで試す場合は `grading` 全体を省略します。`fallback` は任意です。

```json
{
  "grading": {
    "decision": "./grade-decision",
    "fallback": "./grade-fallback"
  }
}
```

2つの実行ファイルを製品の外に用意します。提案担当・検証担当・レビュー担当とは別のファイルを使い、実行権限を付けます。管理者は各ラッパーと依存コード、接続先、モデル、認証ファイルを固定してください。ラッパー自体の内容は承認対象に含まれますが、外部のモデルやラッパーが読み込む設定までは固定されません。

`grade-decision` の例

```sh
#!/bin/sh
exec python3 -I /opt/software-rsi-factory/workers/grade_model.py --role decision --config /etc/software-rsi-factory/decision.json
```

`grade-fallback` の例

```sh
#!/bin/sh
exec python3 -I /opt/software-rsi-factory/workers/grade_model.py --role fallback --config /etc/software-rsi-factory/audit.json
```

`decision.json` は[Decision Model の接続設定](decision-model.md)に合わせます。モデルは質問 `grade` に対し `low`、`medium`、`high`、`critical`、`unknown` のいずれかを選びます。

```json
{"provider":"liquid","url":"http://127.0.0.1:18091/systemone","model":"decision-model"}
```

`audit.json` は Chat Completions の `response_format.type = "json_schema"` に対応した監査用モデルを指定します。回答は `{"grade":"high"}` のような JSON オブジェクト1つです。スキーマの非対応や不正な応答があった場合も、制約を緩めた再問い合わせは行いません。

```json
{"url":"http://127.0.0.1:18092/v1/chat/completions","model":"audit-model"}
```

## 動作確認

```sh
cargo build --locked
python3 tests/grades-smoke.py
```

一時 Git リポジトリ、実際の制御・監視・監査バイナリ、ループバックの模擬モデルを使用します。明示的な判断保留と通信障害の区別、誤った承認、正常な承認、監査記録の不一致を確認します。外部モデルの判断精度はこの試験の対象外です。
