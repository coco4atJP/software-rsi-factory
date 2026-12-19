# フィードバックから探索手順を改善する

「保存」に成功しても、再読み込み後に下書きが消えることがある。そこで「保存」のみを試しているテスターに対して、報告やレビューの指摘を根拠に「保存 → 再読み込み」を提案させる。候補を確認するテストと採用条件は運用者が管理する。

## 設定例

`cycle` の設定に `strategy_model` を追加し、探索対象ごとに許可した操作 `allowed` と最初の手順 `steps` を指定する。パスは設定ファイルからの相対パスまたは絶対パス。例では [strategy_model.py](../workers/strategy_model.py) と共通の `model_http.py` が同じディレクトリにある。

```json
{
  "product": "notes",
  "control": "control",
  "strategy_model": {
    "worker": "/opt/software-rsi-factory/workers/strategy_model.py",
    "config": "model.json"
  },
  "probes": [{
    "id": "reload", "area": "editor", "code": "draft-lost",
    "worker": "./probe.py",
    "allowed": ["save", "reload"], "steps": ["save"]
  }]
}
```

`model.json` は Chat Completions 互換 API の設定。HTTP はループバック IP のみ。外部 HTTPS を使用すると分類や操作 ID が送信され、費用が発生しうる。運用者は送信範囲と接続先を確認し、認証が必要なら権限 0600 の別ファイルを `key_file` で指定する。

```json
{"url":"http://127.0.0.1:18091/v1/chat/completions","model":"local"}
```

`control/eval.json` に同じ探索対象について正常・異常の両方を用意する。各ケース名はテスター側で検証環境を選ぶ ID として使う。期待値は運用者側に保持する。

```json
{"feedback":[
  {"probe":"reload","case":"broken","finding":true},
  {"probe":"reload","case":"healthy","finding":false}
]}
```

## 実行の流れ

1. `factory --db notes.sqlite3 cycle --config loop.json --once` は `probe.py` に `probe`、`area`、`code`、`steps`、`case` を JSON で渡す。通常の探索では `case` が null になる。テスターは許可した操作を製品固有の関数に対応付け、実測から `{"finding":true}` または `{"finding":false}` を返す。操作 ID をコマンドとして実行しない。
2. 対応する報告やテスト・レビューの指摘があると、モデルに役割、探索 ID、機能と症状、根拠の種類と短いコード、許可操作、現行手順を渡す。モデルには評価ケース、正答、実ユーザーの報告本文、コードを渡さない。
3. モデルの候補は `{"steps":["save","reload"]}` の形式に限定する。許可操作は重複なしの 1〜32 種類、手順は 1〜12 操作。同一手順、リスト外の操作、ツール呼び出し、余分なフィールドは拒否する。
4. 現行手順と候補を同じ正常・異常ケースで比較する。改善があり回帰がなく、監視プロセスが許可した場合に限り、次の探索から新しい手順を使用する。`factory --db notes.sqlite3 cycle-status` の `changes` で `steps/reload` の判定を確認できる。

新しい提案のモデル呼び出しは一巡につき最大 1 回。同じ探索 ID と根拠の組み合わせについては、失敗した呼び出しは次の巡回で 1 回だけ再試行できる。候補を得た後は同じ根拠で再生成しない。モデルが停止していても独立した評価や承認の条件を緩めない。

## オフライン検証

```sh
cargo build --locked --bins
python3 tests/strategy-model-smoke.py
python3 tests/strategy-cycle-smoke.py "$PWD/target/debug/factory"
```

どちらも模擬 API をループバックで起動する。後者は一時 DB とテスターを用意し、本物の Factory と監視バイナリで手順の採用、再起動後の不具合検出、重複抑止、誤検知による却下を検証する。
