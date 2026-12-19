# 掲示板から仕事を取る

`factory cycle` は製品の Issue を SQLite の掲示板に掲載します。担当が仕事を取った時点で実行を予約し、検証と監視判定を通った候補だけを統合します。テストとフィードバックも Swarm の部署です。監視・監査担当にはこの掲示板から仕事を割り当てられません。

| 部署 | 仕事 | 完了時の引き渡し |
| --- | --- | --- |
| `testing` | 実製品の探索ワーカーを実行。標準担当は `tester` | 新しい不具合を `agent-tester` の観測として受信箱に記録。連続失敗は重複させず、正常に戻った後の再発は別件にする |
| `engineering` | 自分が担当できる Issue を選択。提案は独立したテスト・レビューを受ける | 不合格理由を次の担当とフィードバック部署へ渡す。統合済みの変更も学習の資料になる |
| `feedback` | `eval.json` がある巡回で探索結果、報告、差し戻し理由を評価。標準担当は `triage` | 探索頻度・探索手順・担当選択の候補を監視に提出。採用判断は監視側に残る |

テストとフィードバックには再利用する定期作業のカードがあります。巡回時に各部署の担当が自動で受け持ち、実行結果を記録します。部署を再編して担当を設定した場合は、探索ワーカーに `persona` と `unit`、手順設計ワーカーに `persona` を追加して渡します。既定のワーカー契約は変わりません。

## 予約を試す

[ノートのデモ](closed-loop-demo.md)と同じ製品を、新しいローカルディレクトリに用意します。Git と Python 3、Rust stable が必要です。以下の例では製品の修正だけを予約制にします。常駐時も同じ CLI から予約できます。

```sh
cargo build --locked
run=$(mktemp -d)
python3 - "$run" <<'PY'
import json, pathlib, sys
sys.path.insert(0, "examples/closed-loop")
import demo
root = pathlib.Path(sys.argv[1]).resolve()
demo.setup(root)
config = root / "loop.json"
demo.write_json(config, dict(json.loads(config.read_text()), manual_claims=True))
PY
factory_notes() { target/debug/factory --db "$run/notes.db" "$@"; }
notes_board() { factory_notes board --config "$run/loop.json" "$@"; }
factory_notes cycle --config "$run/loop.json" --once
notes_board list
ticket=$(notes_board list | python3 -c 'import json, sys; print(next(t["ticket"] for t in json.load(sys.stdin)["tickets"] if t["state"]=="open"))')
notes_board claim --ticket "$ticket" --persona storage
factory_notes cycle --config "$run/loop.json" --once
factory_notes cycle-status
```

1. 最初の巡回で、探索担当が下書きの消失を見つけます。修正は未着手で、`open` は 1 です。
2. `storage` が予約すると `claimed` になります。開始前なら `notes_board release --ticket "$ticket" --persona storage` で返却できます。
3. 予約したまま次の巡回を実行すると、保存担当が最初からノートごとの保存先を分けます。修正 1 試行、統合 1 回になります。代わりに `frontend` を選ぶとレビューで差し戻され、次の担当向けに別のチケットが出ます。

`board --config ... list` と `cycle-status` の `board` は、進行中を優先した直近 128 カードと最近の 64 イベントを返します。作業履歴の表示に使っていた `board --run ...` も引き続き使えます。掲示板のイベントは約 2,048 件で順次入れ替えます。試行記録、証拠、統合履歴は別に残ります。

ローカルダッシュボードの SWARM 欄では部署別の未完了件数、最近の未完了作業 8 件、最新イベント 12 件、自己改善の承認待ちを確認できます。予約・承認の操作はできません。画面描画の入口は [`src/http/dashboard.rs`](../src/http/dashboard.rs)（フロントエンドは [`src/http/dashboard.js`](../src/http/dashboard.js) / [`src/http/dashboard.css`](../src/http/dashboard.css)）、ボード履歴の取り込みと集計は [`src/board.rs`](../src/board.rs) です。

## 自動取得・予約・外部エージェント

- 通常は予約のある Issue を優先し、空いた枠に再試行、優先度の高い Issue、通常の Issue の順で自動取得します。同じ優先度では Factory のスコアと掲載順で並べます。90 秒以上経ったもの、または経路数の 2 倍以上の後続カードが出たものは自動取得の先頭に戻します。影響範囲は管理者が設定した経路に限定されます。
- `"manual_claims": true` で、製品の提案を予約済みの Issue に限ります。テスト、フィードバック、承認済み候補の再検証、障害復旧は引き続き動きます。
- `"board_worker": "./pick.py"` を設定すると、予約のない Issue を外部のワーカーが選びます。予約制とは併用できません。パスは `loop.json` 基準です。ワーカーは 12 秒以内に JSON を 1 件だけ標準出力へ返します。

外部ワーカーには同じ優先度の候補が最大 8 件、合計 4 KiB 以内で渡ります。長く待ったカードがある場合はその中で最も古い 1 件を提示します。報告本文や監視用評価データは含みません。次の例では識別子を短縮しています。

```json
{"role":"pick-ticket","offers":[{"ticket":"abc","area":"editor","code":"draft-lost","attempt":1,"priority":4,"eligible":["frontend","storage"]}]}
```

```json
{"ticket":"abc","persona":"storage"}
```

`null` は見送りです。提示されていないチケットや担当の指定はエラーになります。ワーカーが選んでいる最中も予約できます。別の担当が先に予約したチケットをワーカーが選んだ場合は、その巡回では実行しません。

## モデルに Issue と担当を選ばせる

[掲示板のモデルワーカー](../workers/board_model.py) は Chat Completions 互換 API に候補を渡します。常駐時は未予約の候補がある巡回ごとに最大 1 回問い合わせます。`loop.json` に以下の 2 項目を追加し、`manual_claims` は省略するか `false` にします。

```json
{
  "board_worker": "/opt/software-rsi-factory/workers/board_model.py",
  "board_config": "picker.json"
}
```

`picker.json` の例です。URL とモデル名を稼働中のサービスに合わせます。HTTP はループバック IP に限定されます。外部 HTTPS を使う場合は送信範囲と料金を事前に確認してください。認証が必要なら設定に `"key_file": "picker.key"` を加え、秘密鍵は設定ファイルと同じ場所の権限 0600 のファイルに分けます。

```json
{"url":"http://127.0.0.1:18091/v1/chat/completions","model":"local"}
```

API に渡る業務データは領域、症状コード、試行番号、優先度、担当候補、今回限りのチケット番号（`t1`、`t2` など）です。永続 ID、報告本文、ソースコードや評価ケースは送信しません。モデルは `{"ticket":"t2","persona":"storage"}` のように 1 組を選ぶか、`null` で見送ります。実チケットへの変換後、制御側でも担当資格を再確認します。

ツール呼び出しや余分な指示、不正な組み合わせを含む応答、通信の失敗時は、その巡回の製品実行を止めます。HTTP のタイムアウトは 8 秒、ワーカー全体は 12 秒です。見送り・拒否で製品の試行枠は消費しません。ローカルの模擬 API から Git 統合までの確認には `python3 tests/board-model-smoke.py` を使えます。

## 予約と停止の境界

予約の期限は 120 秒です。SQLite のトランザクションで競合を解消し、実行中は再予約を禁止します。期限切れ、担当資格の取り消し、未着手で証拠が変わった Issue への予約は無効になります。再試行では同じ担当を除き、監視側の上限を引き継ぎます。承認待ちでは元の担当・差分を再検証します。対応する報告件数や分類方針が変わると古い承認を無効にします。停止中に予約だけで実行を開始することはできません。

`--persona` は担当ロールの指定です。利用者を認証する機能はありません。DB と設定ファイルは信頼する制御プロセス・運用者だけが扱い、外部の Agent にはワーカーの入出力だけを渡してください。プログラムの実行権限と資格情報は [監視の配置](monitor.md) に従って分離します。手動のスモークテストは `python3 tests/board-smoke.py` です。
