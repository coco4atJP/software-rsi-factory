# 製品の修正案とレビューにモデルを使う

[製品のローカル統合](delivery.md) の `worker` と `reviewer` に別々の実行ファイルを指定する。どちらも [delivery_model.py](../workers/delivery_model.py) を呼ぶ。提案者には許可したファイルの本文、レビュアーにはテストを通ったコミットの実際の差分を渡す。両者は会話履歴を共有しない。テスト、監視側の判定、ブランチ更新は引き続き Factory が担当する。

## 接続設定

製品リポジトリの外に運用者が管理するディレクトリを作る。以下の例では `/etc/software-rsi-factory/product/` を使う。

`adapter.json` では対象の `area/code` ごとに期待する動作を指定する。未登録ならモデルを呼ぶ前に停止する。

```json
{
  "propose": "proposer.json",
  "review": "reviewer.json",
  "expectations": {
    "clock/unit": "時間数を分数に換算する。小数の時間数も受け付ける。"
  }
}
```

`proposer.json` と `reviewer.json` は各モデルの Chat Completions 互換 API を指す。別々にモデルや認証を設定できる。例はローカルの提案用モデル。

```json
{"url":"http://127.0.0.1:18091/v1/chat/completions","model":"local-coder"}
```

HTTP はループバック IP 限定。認証を使う場合はモデル設定に `"key_file":"api-key"` を追加し、鍵は同じディレクトリの権限 0600 のファイルに置く。HTTPS で外部 API に接続すると実際のコード・差分・期待動作が送られ、利用料が発生しうる。対象ファイル・接続先・送信許可を事前に確認し、秘密や個人情報を含むファイルは対象から外す。リダイレクトと環境変数によるプロキシは使わない。

## 実行ファイル

`worker` に指定する `propose` は以下のように作成する。Python スクリプトと同じ場所に共通の `model_http.py` も置く。

```sh
#!/bin/sh
exec /usr/bin/python3 -B /opt/software-rsi-factory/workers/delivery_model.py \
  --role propose --config /etc/software-rsi-factory/product/adapter.json
```

`reviewer` に指定する `review` は別のファイルにし、上の `--role propose` を `--role review` に変更する。両方に実行権限を付ける。Factory は環境変数をクリアするため、ラッパー内のパスは絶対パスにする。検証用の `check` は独立した実行ファイルを指定する。

## 入出力と動作確認

- 提案モデルには取得した全許可ファイル、症状の分類、担当ロール、前回の失敗コードを渡す。報告本文、個別の根拠 ID、実行ログは渡さない。
- モデルは `{"edits":[{"path":"src/time.py","before":"return h * 100","after":"return h * 60"}]}` の形式で、元のファイルで一意に特定できる置換を 1〜32 件返す。許可外のパス、重なり、曖昧な位置、無変更、ツール呼び出しは拒否する。アダプターがローカルで unified diff を生成する。
- レビュアーには分類と対象パス、実際の差分だけを渡す。承認時は `{"approved":true}`、却下時は `{"approved":false,"reason":"wrong-result"}` のように短い理由コードを返す。
- ワーカー入力の上限は 1 MiB、出力の上限は 256 KiB。モデルの HTTP 応答は 32 KiB まで。設定・入力のエラーは終了コード 20、HTTP 通信等は 21、不正な回答は 22。接続失敗時に固定回答へ切り替えない。

`python3 tests/delivery-model-smoke.py` はループバックの模擬 API と一時 Git リポジトリで、両ラッパーの通信、差分適用、レビューの承認・却下、不正な出力の拒否を検証する。実プロバイダーへの接続は行わない。
