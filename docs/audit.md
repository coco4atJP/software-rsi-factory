# Swarm の外から工場を監査する

[掲示板](board.md)を使うテスト・フィードバック・開発の各部署は仕事を選びます。稼働を許可する権限は Swarm の外に分けました。

| 担当 | 何を観測するか | 権限 |
| --- | --- | --- |
| `factory-monitor watch` | 既定で5秒ごとに進捗・監視ポイント・活動数・独立監査の期限を観測 | 短い稼働許可の更新か拒否 |
| `factory-monitor check` | 採用候補ごとに改善・回帰・対象パス・試行数・承認を確認 | その候補だけの採否 |
| `factory-auditor` | 既定で60秒ごとに SQLite を読み取り専用で開き、記録を再集計。必要なら別のモデルで精査 | 監査許可と、管理者の確認まで続く停止措置 |
| 管理者 | 監査記録、変更前後の証跡、承認対象のダイジェスト | 一時停止、個別承認、監査指摘への対応 |

## 再現テスト

```sh
cargo build --locked
python3 tests/audit-smoke.py
```

一時 Git 製品の下書き消失を再現し、実際の制御・監視・監査バイナリを起動します。監査中に DB を書き換えないこと、監査失効、試行と統合の不一致、変更過多、持続する停止、再開を確認します。モデルだけはループバックの模擬応答を使います。単一ユーザーのテストでは OS の権限分離を検証できません。

Linux x86_64 で非特権ユーザー名前空間と Bubblewrap が使える場合は、`python3 tests/mount-isolation-smoke.py` で書き込み先の分離も確認できます。各プロセスに専用のマウントを用意し、他のプロセスの許可・台帳・管理者設定・バイナリへの書き込みを含む18通りを検査します。実際の Git 統合と監査停止まで実行します。配備先のアカウント設定やネットワーク隔離は別途確認してください。

## 独立して配備する

[監査](../deploy/factory-auditor.service)・[監視](../deploy/factory-monitor.service)・[制御](../deploy/factory-cycle.service)の3ユニットを使います。監査は制御プロセスが初回にテーブルを作るまで許可を出さず、DB が読めない間は5秒以内に再確認します。制御側の `loop.json` は [常駐設定](cycle.md) の `watch` に合わせてください。

| パス | 書き込めるアカウント |
| --- | --- |
| `/var/lib/software-rsi-factory/factory-rust.sqlite3`、同階層の `heartbeat.json` | `software-factory` |
| `/run/factory-monitor/permit.json` | `software-factory-monitor` |
| `/var/lib/factory-auditor/permit.json` と同階層の監査記録 | `software-factory-auditor` |
| `/etc/software-rsi-factory/monitor/`、バイナリ、監査アダプタと依存コード | 管理者のみ |

3アカウントに共通の読み取り用グループ `software-factory` を設定します。ディレクトリは 0750、共有する記録は 0640。監査モデルの鍵は監査アカウントだけが読める 0600 の別ファイルへ置きます。製品のビルドやテストで未信頼コードを実行する際は、これらのアカウントへのアクセス権を持たない隔離環境を使います。

独立監査を有効にするには、監視サービスに `--audit-permit` が必要です。配備例には指定済みです。手元の単発デモではこの引数を省略できるので、単発の成功を独立監査の証拠にはできません。

```sh
factory-auditor --db /var/lib/software-rsi-factory/factory-rust.sqlite3 \
  --control /etc/software-rsi-factory/monitor \
  --permit /var/lib/factory-auditor/permit.json --interval 60
```

```sh
factory-monitor watch --control /etc/software-rsi-factory/monitor \
  --heartbeat /var/lib/software-rsi-factory/heartbeat.json \
  --audit-permit /var/lib/factory-auditor/permit.json \
  --permit /run/factory-monitor/permit.json --poll 5 --max-age 300
```

## 監視ポイントと停止条件

制御側は `boot`、`probe`、`triage`、`board`、`dispatch`、`learn`、`evolve`、`idle` または `error` を通知します。監視側は最新の通知を周期的に読みます。短い工程を取りこぼさないように、履歴を SQLite に直近約 4,096 件、`cycle-status` に直近 18 件残します。監査側が時間窓内の順序、許可の欠落、エラーの集中を調べます。停止措置は次の許可確認で効き、実行中のプロセスを強制終了する機能はありません。

制御ディレクトリの任意の `audit.toml` に次の上限を設定できます。値は既定の例です。

```toml
window_seconds = 60
max_attempts = 24
max_failures = 8
max_findings = 64
max_pending = 64
max_revisions = 8
max_claims = 64
max_starts = 512
```

- 監査は試行、レビュー差し戻しなどの失敗、テスト由来の発見、自己改善版の追加を、直近の時間窓と前回の正常監査以降の両方で集計します。未完了数は現在値です。掲示板の予約・着手は直近のイベント履歴から数えます。上限を超えたら停止します。
- 担当資格、統合済みジョブと試行の一致、採用済みの変更と評価記録の対応も検査します。工場自身の変更には管理者承認の記録を要求します。
- 高速監視は監査記録の累積値と最新の通知の差も検査します。DB 側の更新が通知より先に進んでいる場合、次の通知が届くまで保留します。
- 監査が失効するまでの最長時間は `2 × 監査間隔 + 1` 秒です。稼働許可の期限は `2 × 監視間隔 + 1` 秒、監査の期限、進捗・通知の期限のうち最も早いものです。監査プロセスが異常停止したときも、最後の許可の期限まで動く可能性があります。

## モデルを追加する

監視に [Decision Model](decision-model.md) を組み合わせる場合は `watch` に `--decision-worker /opt/software-rsi-factory/workers/monitor_decision_model.py --decision-config /etc/software-rsi-factory/watch-model.json` を加えます。監視ポイントと集計値を送ります。配備例の監視サービスでは `PrivateNetwork=true` のため、接続先を用意し、必要に応じて管理者がネットワーク設定を変更してください。

低頻度監査には `factory-auditor` に `--decision-worker /opt/software-rsi-factory/workers/audit_model.py --decision-config /etc/software-rsi-factory/audit-model.json` を加えます。設定例は以下です。

```json
{"url":"http://127.0.0.1:18091/v1/chat/completions","model":"audit-model"}
```

監査モデルには累計、時間窓内の件数、未完了数、掲示板の予約・着手、上限到達、撤回、隔離、拒否、巡回エラー、同一経路の最大統合回数を渡します。応答待ちは監査周期以内、最長45秒です。許可の更新前に台帳とルールを再取得し、判断中に発生した異常も確認します。ソース、報告文、パス、担当名は渡しません。モデルはルールを緩められません。監査モデルが `block` または `review` を返したら停止を記録します。設定したモデルの通信・形式エラー時は正常に戻るまで許可を出しません。既定では両モデルとも無効です。

## 停止からの復旧

1. `permit.json` の `reason` と `incident`、サービスログ、`cycle-status` の証跡を確認します。通常の管理者操作による一時停止は [監視手順](monitor.md) の `pause` です。
2. 監査で検出した異常を解消し、管理者が `incident` の UUID を制御ディレクトリの `audit-ack` に1件だけ書きます。候補承認用の `approval` とは別です。
3. 監査が再検査し、正常な場合だけ停止を解除します。同じ異常が続いていれば新しい UUID を発行します。確認後に管理者が `audit-ack` を取り除きます。プロセス再起動だけでは `permit.json.halt` は消えません。

監査は DB の保存記録を独立に読みます。監査の前提には記録を生成する制御コード、SQLite、OS アカウントの分離、時計の信頼性が含まれます。Git や製品の状態を監査側が完全再実行する仕組みではありません。

監査の `--interval` は1〜120秒で、許可の寿命は最長121秒です。処理時間と再実行の余裕を確保するため、常駐時は既定の60秒を推奨します。
