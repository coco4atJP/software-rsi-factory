# 専用VMで運用する

目標はチャットやブラウザを閉じても回る Factory。エージェントの共有ボードと、人が見るダッシュボードは別の入口です。ダッシュボードを止めても常駐処理には影響しません。

| 役割 | 現在の実装 |
| --- | --- |
| Factory 常駐 | ローカル Harness の `runs/<run-id>/board.jsonl` を監視し、変更分を冪等に取り込み。現在の実装は変更検知時にそのファイルの先頭から再読込 |
| ローカル Issue 化 | `collect` で入った構造化フィードバックを定期分類。操作の詰まりは要調査、反復する症状は分類待ち。GitHubへの発行はまだしない |
| Dreaming | サービス設定で1時間ごとに既存の合成プローブ3件。最終実行時刻と指摘の重複排除はDBに保存。新しい仮説の生成・モデル呼び出しはしない |
| 人向け画面 | 独立した読み取り専用プロセス。稼働時刻・Dreaming・直近25イベント。ループバック限定、書き込みや実行の操作なし |
| Swarm 実働 | 外部で起動した Harness は取り込み可。自動 dispatch・有料呼び出し・PR・マージ・リリースはまだ無効 |

## Linux / systemd

Python 3.11+。作成済みの専用VMに管理者が以下を構成する。ソースは信頼できるコミットを `/opt/software-rsi-factory` に置き、サービスユーザーには読み取りだけを許す。専用グループ `software-factory` と、同グループをプライマリにしたログイン不可のシステムユーザー `software-factory` と `software-factory-view` を作成する。

```sh
sudo install -d -o software-factory -g software-factory -m 0750 /var/lib/software-rsi-factory
sudo install -d -o software-factory -g software-factory -m 0750 /var/lib/software-rsi-factory/runs
sudo install -m 0644 deploy/factory.service deploy/factory-dashboard.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now factory.service factory-dashboard.service
sudo journalctl -u factory.service -u factory-dashboard.service -n 50
```

外部 Harness の `SWARM_RUNS_DIR` とログの読み取り権限をこの配置に合わせる。信頼できる同一ホストのログだけを対象にし、実行者のホームや認証情報はサービスと共有しない。複数の常駐プロセスを同じDBに対して起動しない。Harness 生ログには指示等が残り得るので、公開やダッシュボードへの直結はしない。

ダッシュボードはVMの外から直接公開せず、認証済みSSHを使用する。手元で `ssh -N -L 8787:127.0.0.1:8787 <vm-host>` を実行し、`http://127.0.0.1:8787/` を開く。

観測だけ止める場合は `sudo systemctl stop factory-dashboard.service`。Factory を止める場合は `sudo systemctl stop factory.service`（VM再起動後も無効にするなら `disable --now`）。この停止は別途起動された Harness 実行には伝播しない。DBのバックアップは稼働中に単純コピーせず、SQLiteのオンラインバックアップを使うかFactoryを止めて行う。生ログの保存期間とVMのディスク上限は運用側で決める。

## フィードバックの入口

送信元は自社の許可された収集器に限定する。操作はユーザーが許可した記号イベント（失敗や操作の詰まり）だけ、レビューは確認済み・構造化された所見だけ。本文・生の操作軌跡・入力値は送らない。たとえば同じ症状について独立したイベントIDが2つ届くとローカル Issue にまとまる。自動収集器や GitHub Webhook は未接続。

```sh
printf '%s\n' \
  '{"event_id":"review-242-1","source":"review","area":"editor","code":"save-retry"}' \
  '{"event_id":"smoke-589-1","source":"runtime","area":"editor","code":"save-retry"}' |
  sudo -u software-factory python3 -m factory --db /var/lib/software-rsi-factory/factory.sqlite3 collect
```

## 実働を載せる境界

常時回すのは監視・キューで、エージェントは仕事があるときに並列起動する。次に入れる実行キューでは、用途ごとの同時実行数、日次予算、ジョブ期限、再起動に耐えるリースを別々に設定する。通常開発が空いたらDreamingに低優先度枠を渡し、提案は通常の検証を経て採用する。runnerを有効化する際は同じプロセスのネットワーク制限を外すのではなく、別の権限・認証・隔離を持つ worker として起動する。自動採用の評価基準や予算上限を、変更候補自身が書き換えられるようにしない。
