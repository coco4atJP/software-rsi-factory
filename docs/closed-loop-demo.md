# ノートの下書きで試す自動改善

一時 Git リポジトリに、タブを閉じると下書きを失う小さなノートアプリを作ります。人間の報告を入力せず、[探索ワーカー](../examples/closed-loop/probe.py) が保存と再表示を試すところから始まります。

## 実行

Linux または macOS で Rust stable、Git、Python 3 を使用します。ビルド後のデモはオフラインで動き、API キーは不要です。

```sh
cargo build --locked
python3 examples/closed-loop/demo.py
```

[デモ](../examples/closed-loop/demo.py) は毎回別プロセスで `factory cycle --once` を実行します。進捗を標準エラーに、検証前後の内容と最終カウンターを JSON で標準出力に書きます。失敗すると非ゼロで終了します。

| 場面 | 確認できること |
| --- | --- |
| 探索 | 当初は「開き直す」「保存直後に読む」「新規ノートを開く」のうち 1 件ずつ巡回します。開き直すと下書きが消えます。この探索方法は別の異常例・正常例でも検証され、以後は毎回の確認に採用されます。 |
| 初回の修正 | `frontend` が永続保存を有効化。単一ノートの試験は通ります。独立したレビューで、2 件目の保存が 1 件目を上書きする問題を見つけて差し戻します。 |
| 再試行 | `storage` がノートごとに保存先を分けます。検証と監視判定を通ったコミットだけがローカルの `factory/integration` に入ります。 |
| 採用後 | 2 件の下書きが `tea` と `coffee` に復元されます。担当選択の更新と、3 回の再巡回で同じ修正が再度走らないことを確認します。 |
| 再発 | デモが同じ不具合を新しいコミットで再投入します。管理者の一時停止中は何も変更されません。再開した最初の巡回で再発を検知し、`storage` が 1 試行で解決します。 |

最後の `initial_attempts` は 2、`recurrence_attempts` は 1 になります。合計 3 試行・2 統合です。固定されたノートの事例で、採用した方針が次の実行に反映されたことを示します。汎用的な修正精度や高速化率を測るベンチマークには使えません。

## 実行後に調べる

`--keep` に**まだ存在しないディレクトリ**を指定すると、一時 DB、制御設定、サンプル製品を残します。通常の実行では終了時に削除します。

```sh
python3 examples/closed-loop/demo.py --keep local-runs/notes
target/debug/factory --db local-runs/notes/factory.sqlite3 cycle-status
git -C local-runs/notes/product log --oneline factory/integration
git -C local-runs/notes/product diff main factory/integration
target/debug/factory --db local-runs/notes/factory.sqlite3 dashboard
```

[ローカルダッシュボード](http://127.0.0.1:8787/) には保存済みの結果が出ます。デモの巡回は既に終了しています。

## 検証範囲

Rust の制御ループ、SQLite、Git、独立したテスト・レビューのプロセス、監視バイナリによる採否判定を実行します。提案、レビュー、判定用の事例は再現可能な固定プログラムとデータです。学習するのは探索方法の採否と担当の選択です。外部モデルの推論、OS アカウントによる隔離、製品の本番配備は含みません。

デモ専用の管理者設定では `auto_swarm = true` にしています。[監視の既定設定](monitor.md) では Swarm の変更に人の承認が必要です。サンプル製品の変更範囲は `storage.json` に限定し、元の `main` と作業ツリーは保持します。
