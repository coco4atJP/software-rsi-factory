# 追加ランタイムの Pi と Decision Model

運用者が worker と設定ファイルを指定します。設定内の相対パスはそのファイルの親ディレクトリ起点です。生成した Rust に実行パス、接続先、鍵を渡しません。

## Pi に修正案を依頼する

[実行アダプター](../workers/runtime_pi.py) の設定例です。[既存のインストール手順](factory-execution.md) で固定した Pi 1.10.0 と Node.js 22.19.0 以上を使います。

```json
{
  "node": "/usr/local/bin/node",
  "pi": "/opt/pi/node_modules/.bin/pi",
  "pi_agent_dir": "pi-agent",
  "model": "local/notes",
  "routes": {
    "editor/draft-lost": {
      "paths": ["storage.json"],
      "expected": "ノートごとに下書きを保存し、再読み込み後も復元できること。"
    }
  }
}
```

運用者専用の `pi-agent/models.json` にローカルの接続先を設定します。

```json
{"providers":{"local":{"baseUrl":"http://127.0.0.1:18091/v1","api":"openai-completions","apiKey":"fixture","models":[{"id":"notes","contextWindow":8192,"maxTokens":1024}]}}}
```

選択したプロバイダーとモデルだけを一時設定にコピーします。Pi は設定でコマンドを実行できるので、管理者が確認した静的な設定を製品リポジトリの外に置きます。個人用の設定や認証を共有しません。拡張、MCP、組み込みツール、セッション保存、プロジェクト設定を無効にして一時ディレクトリで実行します。操作対象と許可ファイルの集合が一致した場合のみ、対象ファイル全文と期待動作を標準入力から渡します。Pi の接続先にはこの情報が届きます。秘密を含むファイルは対象から除外してください。外部への送信と料金については接続前に確認します。

提案は 1〜32 件の一意で重ならない文字列置換に限定し、差分に変換します。45 秒を超えた実行はプロセスグループごと停止します。Git への反映と検証はコントローラーが行います。

[初期設定スクリプト](setup.md)で Pi を提案担当に選ぶと、同じワーカーが `--config pi.json` で起動します。API キーは `pi.json` の `key_file` に製品外の通常ファイルのパスを指定すると、起動ごとに読み込めます。相対パスの基準は設定ファイルの親です。鍵ファイルの権限を `chmod 600` にし、HTTPS またはループバック IP の HTTP に接続してください。Pi の出力処理や再考手順を変更する方法は [Pi 自身の改修](harness-rsi.md)を参照してください。

## Decision Model に追加の注意が必要か尋ねる

[判定アダプター](../workers/runtime_decision.py) は [System One](decision-model.md) と同じ設定を読みます。

```json
{"provider":"liquid","url":"http://127.0.0.1:18091/v1/systemone","model":"fixture"}
```

Gemini では `provider` を `gemini` に設定し、エンドポイント末尾を `/decisions` にします。送信する状態は実行地点、試行回数、前回の成否の区分、入力バイト数の整数 4 個だけです。`answers.attention.choice` の `yes` と `no` を真偽値に変換します。低信頼度、未知の回答、通信失敗はエラーです。判定に監視や承認の権限はありません。

## 確認

```sh
python3 tests/runtime-adapters-smoke.py
FACTORY_TEST_PI=/opt/pi/node_modules/.bin/pi python3 tests/runtime-adapters-smoke.py
```

上は模擬 CLI、下は実際の Pi CLI も実行します。どちらもモデルの応答はローカルの固定データです。
