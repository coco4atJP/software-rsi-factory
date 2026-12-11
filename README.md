# Software RSI Factory

人が「何を良くするか」を決め、稼働中のソフトウェアから得たフィードバックで製品を改善する。その過程で見つかった工場側の失敗も計測し、開発の仕組み自体を改善する。

## まず動かす

Python 3.11 以上。外部パッケージ、API キーは不要です。

```sh
python -m factory demo
python -m unittest discover -s tests -v
node --test tests/browser-friction.test.mjs  # Node 20以上・ブラウザアダプターのみ
```

デモは一時 DB を使います。同じ障害が複数の作業セッションで別名として観測されたケースから、製品改善候補と、工場の分類漏れを直す候補を表示します。別に用意した評価セットで現行設定と候補を比較し、明示的な承認コマンドで切り替えた後、ロールバックします。コマンドの実行先はローカルのみです。

## 自分の入力を試す

```sh
python -m factory --db local.sqlite3 collect < fixtures/example.jsonl
python -m factory --db local.sqlite3 report
python -m factory --db local.sqlite3 evaluate
python -m factory --db local.sqlite3 promote --approve
python -m factory --db local.sqlite3 rollback
```

`collect` は JSONL を標準入力から逐次受信します。アプリ側が構造化イベントを出せば、パイプでつなげられます。各行は `event_id`、`source`（runtime / human / interaction）、`area`、`code` の4項目だけです。自由記述・URL・利用者ID・スタックトレース・生ログは送らないでください。ID は利用者とは無関係なイベント識別子にしてください。既出のイベント ID は集計に足しません。異なる内容で同じ ID が届いた場合はエラーにします。

## ブラウザの操作シグナル

`adapters/browser-friction.mjs` は、同意後に指定した UI 要素の連続操作や明示的なブロックを検知する独立実装です。内容・座標・軌跡は記録せず、通信も行いません。 `drain()` で取り出したイベントだけが入力になります。操作シグナルはバグや感情の判定ではないので、製品改善候補とは別欄に出します。使い方と採用しなかった外部モデルについては [設計メモ](docs/design.md#ブラウザの操作シグナル) に記載しています。

## 4つのライン

| ライン | 引き渡すもの | v0 |
| --- | --- | --- |
| 収集・Issue候補化 | 症状と観測根拠 | 自動受信・重複排除・候補化。外部Issue作成は未接続 |
| 分類 | 難易度・脅威度・重要度、理由 | 差し替え可能な `DecisionModel`。証拠不足は未判定 |
| 実装・PR・マージ | 検証済みの変更 | 同一コミットのCI・レビュー・権限を確認する判定のみ |
| リリース | 検証済み成果物と戻し先 | マージとは別の昇格判定のみ。配布先との接続は未実装 |

## 二つのループ

- **製品ループ**: 観測 → 同じ領域・症状のイベントを束ねる → 根拠イベント付き改善候補。自動で Issue を公開したりコードを書き換えたりはしません。
- **工場ループ**: 分類の取りこぼしを観測 → 分類設定の候補 → 別の固定評価データで現行と比較 → 人が承認 → 切替・再集計。製品と工場の改善を別々に記録します。

詳細は [設計メモ](docs/design.md) と [先行事例](docs/prior-art.md) にあります。現段階では、工場が変えるのは分類設定1種です。LLMでの修正生成・実環境のセンサー・GitHub連携・自動デプロイは未実装です。


## Dreaming（シャドー試行）

```sh
python -m factory --db local.sqlite3 dream --limit 3
```

手動で起動する別ラインです。実ユーザーの報告が無くても、組み込みの合成ケースを試し、見つけた分類漏れをローカルDBへ重複なく記録します。結果は通常の製品Issue候補へ混ぜず、設定変更や外部送信も行いません。


## Swarm Harness と共有ボード

FactoryとSwarm Harnessを別々にチェックアウトし、信頼済みのローカルコピーを渡します。Node.js 20以上。ハーネスやモデルは自動でインストールされません。

```sh
# 実行席の確認のみ。モデルを起動せず、結果をボードに書く
python -m factory swarm-plan --harness ../swarm-harness/swarm-run.mjs --repo . --task "Review tests"
# 同じDBを使う別ターミナルで、ボードを確認・追跡
python -m factory board
python -m factory board --run RUN_ID --follow
# 外で起動したSwarm Harnessのログを取り込む（一回）
python -m factory swarm-import /path/to/RUN_ID/board.jsonl
# 実行中ログを追跡しながら取り込む
python -m factory board --source-log /path/to/RUN_ID/board.jsonl --follow
```

`--db` で同じローカルDBを指定すれば参加プロセスが同じボードを読めます。リモートサーバーやブラウザUIではありません。作業開始、担当、リトライ、検証結果などを取り込みます。タスク原文、プロンプト、コマンド出力はボードへ移しません。ただし元のHarnessには保存される場合があるため、タスクやレーン名に秘密・個人情報を入れないでください。再取り込みは重複を作らず、書きかけの最終行は次に回します。Factory自身からの実モデル実行・自動マージ・リリースはまだ有効にしていません。

## VM常駐とダッシュボード

Factory常駐と人向けダッシュボードは別プロセスです。VMへの配置、SSH経由の閲覧、停止手順は [運用ガイド](docs/vm.md) を参照。自動 Swarm 起動ではなく、構造化フィードバックのローカル Issue 化、既存の Harness 実行の観測、合成 Dreaming が対象です。

## 製品からの報告を試す

[後付けの手順とローカルデモ](docs/integration.md)。画面ごとの報告窓口から、別プロセスのダッシュボードまでの動作を試せます。
