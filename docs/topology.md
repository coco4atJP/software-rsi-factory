# 掲示板の部署を組み替える

[掲示板](board.md)の仕事を、担当範囲の違うチームに分けたり、共通のチームにまとめたりできます。変更の契機はテスト部署の発見、再現試験の失敗、レビューの差し戻しです。採用された編成は SQLite に保存され、再起動後も次の巡回から実際の引き受け候補とテスト担当に反映されます。

## ノート製品での実行例

リポジトリ直下で以下を実行します。外部モデルへの通信はありません。テストごとに一時 Git リポジトリと DB を作ります。

```sh
cargo build --locked
python3 tests/topology-smoke.py
```

[テスト](../tests/topology-smoke.py)では、フロントエンド担当が書いた修正で下書きが上書きされ、レビューで差し戻されます。ループバックの模擬モデルにこの失敗を渡し、保存担当を中心とする開発チーム、再読み込みを検証するテストチーム、報告を分析するチームを編成します。承認後に同じ不具合を再投入すると、保存担当が最初の試行で修正し、Git の統合ブランチに反映されます。編成を元に戻した場合は、再びフロントエンド担当が最初に引き受けます。

## 変更を提案する

[サイクル設定](cycle.md)の `loop.json` に次のどちらかを追加します。省略時は担当範囲の自動再編を無効にし、各ルートの既定メンバーを使います。パスは設定ファイルのある場所から解決します。

候補ファイルを使う場合

```json
{"topology":{"proposal":"topology.json"}}
```

モデルによる自動提案を使う場合

```json
{"topology":{"model":{"worker":"/opt/software-rsi-factory/workers/topology_model.py","config":"model.json"}}}
```

[モデル接続](strategy-model.md)と同じ Chat Completions 互換の設定ファイルを使います。[提案ワーカー](../workers/topology_model.py)に渡すのは現在の編成、担当候補、ルートと探索の識別子、失敗の種別・担当・症状コードです。評価ケース、正答、ソースコード、ユーザーの報告本文は送りません。外部 HTTPS 接続では識別子の送信や利用料金が発生し得ます。ワーカー入出力はそれぞれ 4 KiB までです。1 巡回で最大 1 回、同じ証拠での失敗は再試行 1 回までです。取得済みの候補は承認待ちの間も保存します。

### 編成ファイル

候補ファイルとモデル応答は共通形式です。編成全体を置き換えます。複数のキーを同じチームに割り当てると統合になり、別々のチームに割り当てると分割になります。記載のないキーには既定の担当が戻ります。ファイルでの提案は 16 KiB までです。

```json
{
  "teams": [
    {"id":"persistence","department":"engineering","keys":["editor/draft-lost"],"members":["storage","integration"]},
    {"id":"qa","department":"testing","keys":["reload","read"],"members":["regression"]},
    {"id":"intake","department":"feedback","keys":["*"],"members":["observability"]}
  ]
}
```

| 部署 | 担当範囲 | 選べるメンバー |
| --- | --- | --- |
| engineering | 設定済みの `area/code` | frontend、backend、data、storage、integration、performance、reliability、docs から 1〜3 名 |
| testing | 設定済みの探索 ID | tester、regression、reproducer、accessibility、compatibility から 1 名 |
| feedback | `*` | triage、observability、dreaming、ux-reviewer から 1 名 |

最大 32 チームで、チーム ID と部署内の担当範囲の重複は許可しません。担当を変えても、実行ファイル、試行上限、テスト結果の採否、レビュアー、監視権限は変わりません。独自のテストワーカーは編成時の追加入力 `unit` と `persona` に対応させてください。フィードバック部署が手順を生成する場合は提案ワーカーにも `persona` が渡ります。

## 独立した評価と採用

運用者が監視用ディレクトリに `topology-eval.json` を置きます。この例では履歴による担当の比較と、実際のテストワーカーを使う再現試験を併用します。

```json
{
  "cases": [
    {"department":"engineering","key":"editor/draft-lost","passing":["storage"]},
    {"department":"testing","key":"reload","passing":["regression"]},
    {"department":"testing","key":"read","passing":["accessibility"]},
    {"department":"feedback","key":"*","passing":["observability"]}
  ],
  "checks": [
    {"probe":"reload","case":"unpersisted","finding":true},
    {"probe":"reload","case":"persisted","finding":false}
  ]
}
```

- `cases` は最大 256 件です。既知の合格担当に何試行目で届くかを、現在と候補の両方で比較します。既定の自動引き受け順に、[Factory のスコア関数](policy-wasm.md)、担当選択の学習結果、試行上限を反映します。手動の引き受けや外部選択モデルの判断、未経験の課題での性能は別に確認してください。
- `checks` は最大 16 件です。探索ごとに異常例と正常例の両方を用意し、運用者のテストワーカーに同じ手順とケース ID を渡して新旧の担当で再生します。候補の誤検出、見逃し、実行エラーは採用を止めます。担当名が変わっても動作が同じなら、再生結果による加点はありません。
- 担当範囲を変更したすべてのキーに評価を用意します。テスト部署は `checks` 単独でも評価できます。改善が 1 件以上、回帰と評価漏れが 0 件の候補だけが採用対象です。修正の再試行中や製品候補の承認待ちには、該当する開発チームの変更を延期します。
- [監視](monitor.md)の既定値は `auto_topology = false` です。`factory --db DB cycle-status` の `changes` で `target` が `topology` の提案を確認し、採用時に限り `digest` を管理者の `approval` に書きます。親の編成・ソース版、評価条件、候補、結果が変わると承認を引き継げません。運用者が `policy.toml` で `auto_topology = true` とした場合も監視の審査を通ります。
- 現在の編成を戻すには、採用時の `digest` を管理者の `rollback` に書き込みます。次の巡回で前の編成が復元されたことを確認してから、管理者がマーカーを削除します。撤回前の証拠だけで同じ候補が復活することはありません。
