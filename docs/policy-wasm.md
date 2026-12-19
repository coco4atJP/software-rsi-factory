# Factory の並べ替え関数を Rust で更新する

[標準実装](../swarm/policy.rs) の `score` は担当、輪番で試すテスト、掲示板の Issue の優先度を計算します。候補も同じ引数と返り値を持つ Rust 関数です。実行側が有資格者と対象を先に絞り、割り当て可能な範囲で値の小さい候補を優先します。監査、採用、権限、強制テストの可否をこの値で変更することはできません。

| kind | 比較対象 | slot | age | successes と failures |
| --- | --- | --- | --- | --- |
| 0 | 開発担当 | 候補の位置 | 0 | 当該担当の修正結果 |
| 1 | 輪番のテスト | テストの位置 | 最新の観測番号と当該テストの観測番号との差 | 直近の観測を表す 0 または 1 |
| 2 | Issue | 経路の位置 | 待機秒数、最大 86400 | 当該経路の修正結果 |

例えば、成功回数が多く失敗が少ない担当を優先し、観測の間隔が空いたテストや待機時間の長い Issue を先に扱う候補は次のように書けます。実際の採否は管理者の評価ケースと監査に依存します。

```rust
pub fn score(kind: i32, slot: i32, age: i32, successes: i32, failures: i32) -> i32 {
    if kind == 0 {
        failures.saturating_sub(successes)
    } else {
        0 - age
    }
}
```

## 手元で評価する

Rust stable、Node.js 22.2 以降、Python 3、Linux または macOS を使います。コンパイラに渡すのは Rust ツールチェーンに含まれる `rustc` 実体の絶対パスです。ホームディレクトリと環境変数を分離するので、rustup のプロキシ経由では実行できません。常駐サービスでは `ProtectHome=true` のため、サービスが読み取れる管理者所有の場所にツールチェーンを配備します。

```sh
rustup target add wasm32-unknown-unknown
export RUSTC="$(rustup which rustc)"
export NODE="$(command -v node)"
python3 tests/policy-wasm-smoke.py
python3 - <<'PY' | workers/policy_wasm.py
import json
from pathlib import Path
print(json.dumps({
    "source": Path("swarm/policy.rs").read_text(),
    "cases": [[0, 2, 0, 4, 1], [1, 3, 5, 0, 1], [2, 9, 60, 3, 1]]
}))
PY
```

標準関数の `scores` は `[2,0,0]` です。上の候補では `[-3,-5,-60]` になります。応答の `wasm_sha256` は実行したバイト列の SHA-256 です。コンパイラや最適化の変更によってハッシュが変わる場合があるため、採用時と運用時に同じツールチェーンを使います。

## 受け付けるソースと失敗時の扱い

- 1 回につき ASCII のソース 4096 バイト以内、入力 1〜512 件、各入力は 5 個の符号付き 32 ビット整数です。要求全体は最大 65536 バイトです。
- 関数の署名は上記のとおりです。本体には整数演算、比較、`&&`、`||`、`if`、`else`、`let`、`return` が使えます。ローカル名は `_`、`x`、`y`、`z`、`base`、`weight`、`penalty`、`reward`、`priority`、`value`、`risk`、`total`、`result`。メソッドは `min`、`max`、`abs`、`saturating_abs`、`saturating_add`、`saturating_sub`、`saturating_mul`、`signum` を許可します。
- [ワーカー](../workers/policy_wasm.py) はソースを許可した語彙に制限してから、一時ディレクトリ内で `rustc` を直接起動します。マクロ、属性、コメント、文字列、ループ、再帰、他の関数、外部ファイル参照を受け付けません。ビルドスクリプトや Cargo は実行しません。
- [Node 実行部](../workers/policy_wasm.mjs) はホストからのインポートを拒否し、WASI を渡しません。モジュールの線形メモリは最大 256 KiB です。コンパイルに 7 秒、実行に 2 秒の上限を設け、Linux では子プロセスごとにアドレス空間を 2 GiB に制限します。
- コンパイルエラー、時間超過、ゼロ除算や整数オーバーフローなどのトラップが 1 件でもあればバッチ全体が失敗し、途中までの結果を返しません。未見の入力全てで成立することの証明は行いません。
- コンパイラと Node はホスト上で動く信頼済みの構成要素です。運用ではこれらとワーカーを管理者所有にし、コンパイル環境から機密情報と監査ファイルへの書き込み権限を外してください。

## 採用済みの関数を Git でレビューする

運用者は [export-policy.py](../scripts/export-policy.py) で、現在使っている関数を Factory のローカルリポジトリに 1 コミットとして書き出せます。対象は `swarm/policy.rs` だけです。レビュー用の新しいブランチを作成し、作業ツリー、ステージ済みの変更、既存ブランチを保持します。ネットワーク通信、フックの実行、push、マージ、配備は行いません。

管理者が信頼するスクリプト、ワーカー、ツールチェーンを使用します。以下の変数には運用中の DB、制御ディレクトリ、Factory の Git リポジトリのパス、レビュー済みの親コミットの完全な SHA と採用済みのダイジェストを指定します。

```sh
python3 scripts/export-policy.py --db "$DB" --control "$CONTROL" \
  --repo "$REPO" --base "$BASE" --digest "$DIGEST"
git -C "$REPO" diff "$BASE" "refs/heads/factory/source/$DIGEST" -- swarm/policy.rs
```

- 運用者が確認したダイジェストと `approval` の内容が一致し、`pause` と `rollback` が存在しない場合に使います。既に撤回した版や、承認待ちの版は書き出せません。
- 親コミットのファイルは採用直前のソースとバイト単位で一致する必要があります。前の版もレビュー対象であれば、その版のコミットを次の親に指定します。
- DB の採用記録、ダイジェスト、管理者の `source-eval.json` を照合し、旧版と新版をそれぞれ Wasm に再コンパイルしてハッシュと評価結果を再検証します。最後に DB の更新を短時間だけ排他し、承認と現行版を再確認します。DB の行は変更しません。
- 同じ名前のレビュー用ブランチが存在すれば失敗します。作成後の撤回は既存の Git 履歴に影響しません。書き出した関数の取り込みには、別途コードのレビューとビルド・検証が必要です。取り込んだ版はバイナリに文字列として格納し、自己改修を設定した場合に Wasm 内で使います。

`python3 tests/export-policy-smoke.py` で一時 DB と一時 Git リポジトリを使い、採用、書き出し、承認の照合、差分、撤回を検証できます。
