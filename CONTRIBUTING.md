# ハッカソン中の開発

最初に [README](README.md) の `demo` を実行します。持ち込みのデータや認証情報は不要です。アプリを触って確かめたい場合は、READMEの製品デモ・Factory・ダッシュボードの3プロセスを起動してください。同じ作業ディレクトリか、同じ `--db` を指定します。

## 作業を分ける

- **収集・分類**：JSONL入力と報告窓口、Issueの根拠。実ユーザーの報告、操作シグナル、合成ケースを混ぜない。
- **Factoryの改善**：分類方針を変更する候補、独立した評価、承認、ロールバック。採用条件を緩めて通さない。
- **実行と観測**：Swarmログ、常駐処理、読み取り専用ダッシュボード。現在のドライランは実エージェントを起動しない。
- **配布**：マージとリリースを別々に判断する。既存コマンドは判定のみで、GitHubや配布先には書き込まない。

触る境界が重なるときだけ、先に入出力を合わせます。PRには確認した結果と、通していない経路が分かれば十分です。

## ローカルとCIで確認

```sh
cargo fmt --all -- --check
cargo clippy --locked --all-targets -- -D warnings
cargo build --locked
cargo test --locked
node --test tests/*.test.mjs
```

Rustのテストは一時DBを使います。ブラウザ用アダプタのテストと Swarm Harness のドライラン検証には Node.js 22 以上を使います。本番の資格情報や生ログは必要ありません。

DBが必要な変更は、旧データを残す方針と巻き戻し方法をPRに書きます。ユーザーの報告や作業ログを、そのままテストのデータにしないでください。

## コードの入口

| 変更したいもの | 最初に見る場所 |
| --- | --- |
| CLIの引数と実行順 | `src/main.rs` |
| 受信データの形式・重複排除 | `src/core/events.rs`、報告窓口の許可リストは `src/feedback.rs` |
| 証拠の集約・分類 | `src/core/triage.rs` と `src/core/decision.rs` |
| Issue候補の継続管理 | `src/core/inbox.rs` |
| RSIの評価と承認、Dreaming | `src/core/rsi.rs`、評価入力は `fixtures/eval.json` |
| ローカル監視・サンプル画面 | `src/runtime.rs`、`src/http.rs`、Swarmログは `src/board.rs` |
| ダッシュボード画面・処理レポート | `src/http/dashboard.rs`、`src/http/dashboard.js`、`src/http/dashboard.css` |
| 自己改善サイクル・掲示板運用 | `src/core/cycle.rs`、`src/core/cycle/board.rs` |
