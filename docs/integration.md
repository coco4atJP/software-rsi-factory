# 既存プロダクトに報告窓口を後付けする

この版の実働範囲は **報告窓口 → 構造化イベント → 常駐Factory → ローカルIssue → 読み取り専用ダッシュボード**。GitHubへの書き込み、モデルによる実装修正、リリースは行わない。

## まず手元で動かす

Python 3.11+。リポジトリ直下から、三つのプロセスで同じDBを指定する。

```sh
mkdir -p local-runs
python -m factory --db factory.sqlite3 serve --runs local-runs
python -m factory --db factory.sqlite3 feedback-demo
python -m factory --db factory.sqlite3 dashboard
```

例の製品は http://127.0.0.1:8790/、ダッシュボードは http://127.0.0.1:8787/。保存か書き出しの窓口から1件送ると、Factoryが数秒以内に分類待ちを1件増やす。`python -m factory --db factory.sqlite3 issues` で内容を取得できる。人の報告は1件から調査候補にするが、報告だけで障害を確定したり修正を開始したりはしない。操作の詰まりは、従来どおり別の調査候補として扱う。

## 製品側に接続

1. [設定例](../fixtures/feedback.toml)をコピーし、製品名・画面ごとの報告窓口・選択肢を定義する。異なる製品は別DBにする。
2. [ブラウザアダプタ](../adapters/user-feedback.mjs)を必要な画面に載せ、同一オリジンの既存バックエンドに送る。JavaScript不要の既存報告画面を使う場合も、同じサーバー側の契約に変換できる。
3. 製品のサーバーで認証・レート制限を行った後、Pythonの `factory.feedback.accept` を呼ぶか、引数を固定して `python -m factory --db <db> feedback --manifest <manifest>` の標準入力へ1件渡す。受理するのは `{"id":"<uuid>","port":"save","reason":"save-failed"}` のみ。DBやローカルデモをそのまま外部公開しない。別VMの場合は製品サーバーから認証済みの転送が別途必要。

Factoryが次に改善できる対象は、たとえば報告位置や選択肢、既に許可された情報の使い方。設定を変えた前後で、再現に十分だった報告の割合・原因特定までの時間・報告負担を比べる。現在の設定ファイルに自己変更権限は付けていない。収集範囲の拡大、Computer-useによるアイドル探索や破壊的変更の事前テスト、隔離WorkerによるIssue消化は別の実装段階。
