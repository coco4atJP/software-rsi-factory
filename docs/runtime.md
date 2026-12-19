# 失敗から工場の実行手順を作る

[掲示板](board.md)で引き受けた仕事の差し戻し、テスト失敗、探索の発見を、次のツールを作る材料にします。[担当の採点](source.md)とは別に、[swarm/runtime.rs](../swarm/runtime.rs) のモジュール全体を候補にできます。モジュールには新しい検査関数を定義し、何を調べ、どこで判断を求め、いつ Pi を呼ぶかを記述します。

## 実際に試す

Rust stable、Python 3、Git、Node.js 22.19 以上を使います。

```sh
rustup target add wasm32-unknown-unknown
cargo build --locked
python3 tests/runtime-cycle-smoke.py Runtime.test_synthesize_from_real_contrast_without_model_or_proposal
python3 examples/closed-loop/runtime_tools.py
```

最初のテストはモデルも候補ファイルも使いません。ノートを上書きしてしまう修正と、採用された修正から、違いのある真偽値を見つけます。Rust の検査関数を新しく生成し、管理者の別事例で評価します。承認を模擬してから同じ不具合を戻すと、従来のレビューより手前で上書きの危険を検出します。

二つ目の[デモ](../examples/closed-loop/runtime_tools.py)はモデル応答と Pi を模擬します。テスト部署が下書き消失を発見し、レビューで修正が差し戻されたところで、生成したモジュールを 10 件で比較します。採用後に元の検出器を外し、新しいスキャナーによる発見、テスト前の差し戻し、再試行時の Pi への切り替え、レビュー後の再判定、Git 統合、撤回を通します。コンパイラ、Wasm、Git、監視、監査、SQLite は実物です。以下の指定ではインストール済みの Pi CLI とローカルの模擬モデルを使います。

```sh
FACTORY_TEST_PI=/opt/pi/node_modules/.bin/pi python3 examples/closed-loop/runtime_tools.py
```

この実験で測れるのは固定事例での差と、実行経路が変わったことです。未知の製品で長期的に性能が上がるかは別途測定が必要です。

## 既存の製品につなぐ

[cycle](cycle.md) の設定に次の項目を追加します。worker やモデル設定、Rust コンパイラと Node は管理者が所有し、製品と工場ユーザーから書き込めない場所に置きます。`rustc` は `rustup which rustc` が返す実体を指定します。相対パスは loop.json がある場所が基準です。

```json
{
  "factory_runtime": {
    "worker": "/opt/software-rsi-factory/workers/runtime_wasm.py",
    "audit_permit": "/var/lib/factory-auditor/permit.json",
    "rustc": "/opt/rust/bin/rustc",
    "node": "/usr/local/bin/node",
    "routes": ["editor/draft-lost"],
    "scan": "editor/draft-lost",
    "brief": "保存した下書きが消えたり、別のノートの内容に変わる事故を防ぐ。",
    "model": {"worker": "/opt/software-rsi-factory/workers/runtime_model.py", "config": "designer.json"},
    "pi": {"worker": "/opt/software-rsi-factory/workers/runtime_pi.py", "config": "pi.json"},
    "decision": {"worker": "/opt/software-rsi-factory/workers/runtime_decision.py", "config": "decision.json"}
  }
}
```

- `audit_permit` は別プロセスの [factory-auditor](audit.md) が発行する許可ファイルです。工場は読み取りのみとし、監査ユーザー所有の書き込み先を指定してください。許可が未作成・期限切れ・停止中なら候補評価や実行は進みません。初回は巡回を一度起動すると停止状態で監査用の台帳が作られます。その後、独立監査を起動します。既存のウォッチドッグを設定した場合は、その許可も必要です。
- `routes` は既存の修正経路から明示します。`scan` はそのうち巡回する 1 件です。省略すれば巡回検査は追加されません。[Pi と Decision Model の設定](runtime-adapters.md)は任意で、接続していない機能を使う案は拒否します。
- `model` は [Chat Completions 互換の設定](strategy-model.md)を使います。設計者に渡すのは現在のモジュール、管理者の目的、接続機能の有無、契機の分類、集計値と同じ経路での直近最大 16 件の試行結果です。評価ケース、差分、ログ、報告本文は送りません。外部サービスを使う場合は送信内容と費用を確認します。
- `model` の代わりに `"proposal": "candidate.rs"` を指定するとローカル候補を試します。どちらも指定せず `"learn_json": true` とすると単一経路の修正履歴から検査関数を生成します。全て省略すると採用済みのモジュールだけを実行します。
- `learn_json` は単一 JSON ファイルのトップレベルの真偽値をキー名とともに最大 32 個記録します。同じ作業、基準コミット、対象ファイルで、失敗と成功の両方にある真偽値が 1 個だけ異なる場合に、その表記を追加行から検出する関数を作ります。`"key": false` のような空白を含む文字列に依存します。因果関係は確定しないため、評価ケースと人の確認は重要です。非公開の項目名を含む製品では無効のままにします。

## 生成できるコードと権限

```rust
fn shared_save(data: &[u8]) -> bool {
    data.split(|c| *c == b'\n').any(|line|
        line.starts_with(b"+") && line.windows(17).any(|w| w == b"\"per_note\": false"))
}

pub fn step(point: i32, attempt: i32, prior: i32, advice: i32, data: &[u8]) -> i32 {
    if point == 1 && shared_save(data) { return 1; }
    if point == 0 && prior == 1 {
        if advice < 0 { return 2; }
        if advice == 1 { return 3; }
    }
    0
}
```

| point | 実行地点 | data | 許可する追加動作 |
|---|---|---|---|
| 0 | 再現後、提案の生成前 | 許可パスを改行で連結 | 3 で Pi に提案依頼 |
| 1 | 変更範囲を確定後、テスト前 | Git が作成した差分 | 1 で差し戻し |
| 2 | 必須テストと設定済みレビューを通過後 | 同じ差分 | 1 で差し戻し |
| 3 | テスト部署の巡回 | 統合ブランチの許可ファイルをパス順に改行で連結 | 1 で発見を登録 |

どの地点でも 0 は標準処理を継続します。2 は Decision Model への照会です。初回は `advice=-1`、照会後は通常 0、要注意 1 で再実行します。同じ地点での再照会は拒否します。`attempt` は試行番号、`prior` は初回 0、前回レビュー却下 1、テスト失敗 2、その他 3 です。巡回は両方 0 です。巡回結果だけでは統合できず、通常の再現・修正・検証・承認経路を通ります。

[コンパイラ](../workers/runtime_wasm.py)は最大 8 KiB の ASCII ソースを受け取り、公開関数 1 個と非公開関数最大 31 個を許可します。整数、真偽値、バイト列、分岐、反復を使えます。属性、マクロ、モジュール参照、外部コードの読み込みを拒否します。ホストは生成コードを Rust の一部としてリンクしません。[実行器](../workers/runtime_wasm.mjs)はインポートのない Wasm を毎回新しいメモリで動かします。データは 64 KiB、Wasm のメモリは 256 KiB、実行時間は 1 バッチ 2 秒までです。超過時の入力切り詰めは行いません。コンパイラの仮想メモリ制限は Linux のみです。

新しい検査や実行手順を追加できます。OS のコマンド実行、依存パッケージの導入、通信先や資格情報の追加、監視・テスト・試行上限の撤去は許可しません。Rust、Node、Pi、本体、アダプターとその依存物、間接参照する設定は信頼するインストールに含まれます。製品の検証プログラムは隔離環境で実行します。

## 比較と採用

管理者の制御ディレクトリに `runtime-eval.json` を用意します。次は巡回、Pi、追加判定を省略した JSON 検査用の最小例です。全機能を使う場合の例は [デモの SUITE](../examples/closed-loop/runtime_tools.py) にあります。

```json
[
  {"point":0,"attempt":1,"prior":0,"attention":false,"data":"storage.json","expected":0},
  {"point":1,"attempt":1,"prior":0,"attention":false,"data":"+{\"per_note\": false}","expected":1},
  {"point":1,"attempt":1,"prior":0,"attention":false,"data":"+{\"per_note\": true}","expected":0},
  {"point":2,"attempt":1,"prior":0,"attention":false,"data":"verified","expected":0}
]
```

- 有効な各地点で正常例を 1 件以上、全体で追加動作を期待する例を 1 件以上、合計最大 64 件とします。`attention` は照会した場合の模擬回答です。比較中は外部モデルを呼び出さず、Pi への実送信も行いません。改善 1 件以上、回帰 0 件が必要です。
- `factory --db factory.sqlite3 cycle-status` の `changes` にある `target=runtime` の候補を確認します。`previous` と `proposed` は未信頼のコードです。承認を自動生成するスクリプトに渡さず、実際の変更内容、送信先、評価、根拠、ダイジェストを確認します。
- 管理者は制御ディレクトリの `runtime-grants/<digest>` に対象の 64 桁のダイジェストだけを書きます。通常の `approval` は使いません。管理者以外は作成・変更・削除できないようにし、監視・監査・工場には読み取り権限だけを与えます。次の巡回で再評価し、合致した場合に SQLite の新しい版として採用します。その次の巡回から有効です。運転中は有効な版の許可を残します。
- 許可は製品、経路、直接参照した設定とアダプター、Pi の models.json、親の版、前後のソース、根拠、評価ケース、成績とコンパイル結果に結び付きます。許可の取り消しや設定不一致では実行を保留します。承認済みモジュールのコンパイル結果は、Wasmを起動する前に承認済みハッシュと照合します。モデルが返した `allow` や DB の承認行だけでは実行できません。
- 通常の撤回は許可を残したまま `rollback` に現行ダイジェストを書き、撤回を確認してからマーカーと撤回した版の許可を削除します。旧版に戻すには旧版の許可が必要です。未見入力での実行失敗は基準版の実行で確認し、問題の版を隔離します。許可の取り消しで既に監査が停止した場合は、その版のダイジェストを `rollback` に書くと、停止状態を保ったまま撤回だけを処理します。復旧の確認後、[独立監査](audit.md)の手順で管理者が指摘に対応します。
- バイナリ更新前に停止と DB バックアップを行います。巡回時に試行履歴、再学習の起点、巡回の状態を保存する表が追加されます。旧バイナリはランタイムの検査を知らないため、戻す際は旧版の設定とバックアップも合わせて復元します。
