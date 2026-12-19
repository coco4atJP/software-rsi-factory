# 監視と採用判定

`factory-monitor` は Factory と別の Rust バイナリです。監視サービスが稼働許可を出し、独立検証後の候補ごとに `check` が採否を判定します。提案担当にはどちらの設定も渡しません。

```sh
cargo build --locked --bin factory-monitor
python3 tests/monitor-smoke.py "$PWD/target/debug/factory-monitor"
```

スモークテストは一時ディレクトリとループバックの模擬 Decision API を使います。

## 配置

[systemd ユニット](../deploy/factory-monitor.service) は、以下の所有者と権限を前提にしています。

| 場所 | 所有者・用途 |
| --- | --- |
| `/opt/software-rsi-factory/factory-monitor` | 管理者が独立して配備。Factory からは実行のみ |
| `/etc/software-rsi-factory/monitor` | 管理者が所有する既存ディレクトリ。Factory・監視サービスの両方に読み取りのみ許可 |
| `/var/lib/software-rsi-factory/heartbeat.json` | Factory がアトミックに置換。グループ `software-factory` に読み取り可（0640） |
| `/run/factory-monitor/permit.json` | 別アカウント `software-factory-monitor` だけが更新。Factory は読み取り専用 |

管理者は、配備用バイナリ、実行設定、ワーカーとその依存コードを自己変更対象の Git 作業コピーと分離してください。運用中の監視サービスはネットワークと DB 書き込みを必要としません。提案コードを含むプロセスには、監視側・実行側の認証情報やファイルの更新権限を持たせないでください。同じユーザーでのローカルデモで OS 側の分離は成立しません。

## 停止・再開

管理者が制御ディレクトリに `pause` を作成すると、新規の採用を止め、次の監視周期で稼働許可を取り消します。再開はマーカーの削除後に健全な進捗を確認してからです。既に開始した処理を強制終了する機能はありません。

```sh
target/debug/factory-monitor watch \
  --control /etc/software-rsi-factory/monitor \
  --heartbeat /var/lib/software-rsi-factory/heartbeat.json \
  --permit /run/factory-monitor/permit.json --poll 5 --max-age 60
```

Factory は `{"at":1797393600,"progress":42,"busy":true}` の形式で、現在の UNIX 秒、進捗カウンタ、作業中かどうかを通知します。未到着・未来時刻・期限切れ、または作業中のまま進捗が 60 秒以上増えない場合に監視プロセスが拒否します。停滞の計測には単調時計を使い、監視サービスの再起動時に計測を始め直します。`--once` は単発の状態確認用です。

稼働許可の期限は通常、発行から「監視周期の 2 倍 + 1 秒」以内です。通知や進捗が先に期限を迎える場合は短くなります。受け取る側では `status == "allow"` かつ `issued_at <= 現在の UNIX 秒 < expires_at` のときだけ処理を進めます。稼働許可ファイルの欠落や破損時は停止します。

## 候補の採用

`factory-monitor check --control DIR` は標準入力に 1 件の JSON を受け取ります。信頼済みの実行側は、対象・親版・変更内容・評価根拠に結び付いた SHA-256（小文字 64 桁）を計算し、実差分の相対パスと独立した検証結果を添えます。監視側はこの証跡の出所を認証したり、製品コードを実行してテストを再現したりしません。提案者の自己申告を直接接続しないでください。

```json
{
  "target": "feedback",
  "digest": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "fixed": 2,
  "regressions": 0,
  "attempts": 1,
  "paths": ["feedback.json"]
}
```

- `feedback` と `swarm` はそれぞれ `feedback.json` と `swarm.json` の単独変更に限定します。
- `topology` は組織構成、`factory` は採点関数、`runtime` は [実行手順と検査ツール](runtime.md) の単独変更です。実行手順は通常の承認から切り離し、管理者が保持する `runtime-grants/<digest>` の一致を採用時と使用時に検査します。
- `product` は外部製品リポジトリの 1〜64 ファイルに限定し、監視・承認・テスト等の保護対象と自己改善用の設定ファイルを除外します。
- 改善なし、回帰あり、予算超過、範囲外の変更は、人による承認があっても拒否されます。
- 結果は `status`、`reason`、`digest` です。呼び出し側は終了コード 0、応答形式、ダイジェストの一致、`allow` の全条件を確認します。`needs-approval` は保留、`blocked` は拒否です。入力や設定の不正による異常終了も拒否です。

制御ディレクトリに置く任意の `policy.toml` の既定値は以下です。

```toml
auto_feedback = true
auto_swarm = false
auto_product = true
max_attempts = 3
```

試行回数の上限は 1〜8 回です。実行手順以外で人による確認が必要な場合は、管理者が検証した候補のダイジェスト 1 件を `approval` ファイルに保存します。候補が変わると一致しません。承認は使い捨てではありません。撤回時や適用後は管理者が削除します。

## 補助的なモデル判定

`check` で `--decision-worker /opt/software-rsi-factory/workers/monitor_decision_model.py --decision-config /etc/software-rsi-factory/monitor-model.json` を両方指定すると [Decision Model の設定](decision-model.md) に従い、`provider` が `liquid` または `gemini` のエンドポイントへ問い合わせます。判断対象は `monitor-v1` の固定役割、対象種別、改善・回帰・試行・変更ファイルの件数です。ソースコード・報告文・パス名は送信しません。利用可能なネットワークと費用は管理者が事前に確認してください。

`clear` は既定の規則を維持し、`review` または信頼度 0.5 未満は人の確認を追加します。`block`、不正応答、通信失敗では拒否します。モデル出力によって監視規則を緩和することはできません。
