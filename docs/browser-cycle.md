# Chromium で製品を操作し、改善を再検証する

画面のどこをどう操作するかは [探索ワーカー](explorer.md) が実際のページから選びます。管理者が指定するのは入口、期待する結果、変更してよいファイルです。保存した下書きが消えるような不具合に加え、保存はできてもボタンが押しづらいといった改善点も扱えます。

## サンプルを動かす

ソースから実行する場合はリポジトリ直下でビルドします。配布版では `cargo build` を省き、展開先で残りを実行してください。Node.js 24 を想定しています。

```sh
cargo build --locked
npm ci --prefix tester --ignore-scripts --no-audit --no-fund
tester/node_modules/.bin/playwright install chromium --only-shell

python3 scripts/setup-factory.py init --example usability --out ../notes-factory \
  --model local-coder --url http://127.0.0.1:18091/v1/chat/completions
../notes-factory/run browse
```

`init` は製品と独立した検証設定を作ります。`run browse` は Chromium で試しに操作し、要約を標準出力に返します。修正の依頼、履歴や証跡の保存、Git の変更は行いません。ここまでは開発モデルを起動せずに試せます。インストール済みの Chromium を使う場合は初期化時に `--chrome /絶対パス/Chromium` を指定します。

サンプルでは `fill → click → reload` を行い、再読込後にも文面が残ることを調べます。`usability` なら保存が成功したうえで `reason=small-target`、`observed=20`、`limit=44` が返ります。幅と高さの短い方を CSS ピクセル単位で評価しています。`--example browser` を別の設定先で使うと、保存後に下書きが消える不具合を検出します。

次に [モデルの接続設定](setup.md) と同じ URL とモデル名で開発・レビューを実行します。次の例ではローカルの Chat Completions サーバーを使用します。Pi で提案させるときは初期化時に `--pi /絶対パス/pi` を追加します。

```sh
../notes-factory/run once
../notes-factory/run once
../notes-factory/run status
git -C ../notes-factory/notes diff main..factory/integration
```

1回目は発見した症状を登録し、独立検証とレビューに通った候補をローカルの `factory/integration` へ統合します。2回目は統合結果の再検証です。成功すると [操作画面](operator.md) の「画面探索」で元の操作に対する検証結果を確認できます。モデルが修正できなかった場合の状況は `run status` で確認します。常駐運転には `run supervised` を使います。作業ツリーの切り替え、メインブランチへの統合、リモートへの送信は行いません。

## 既存の静的 Web 製品をつなぐ

事前に Git にコミットされた HTML、CSS、JavaScript を直接開ける製品が対象です。次の条件を製品の外の `../goal.json` に保存します。下書き欄へはテスト文字列 `Factory QA` が入力されます。

```json
{
  "invariant": {"after": "#save", "selector": "#draft", "value": "Factory QA"},
  "reload": true,
  "usability": {"minTarget": 44},
  "maxSteps": 12
}
```

```sh
python3 scripts/setup-factory.py init \
  --repo ../app --product notes --area editor --code save \
  --path app.js --path style.css \
  --expected '保存した下書きを再読込後にも復元し、保存ボタンの縦横を44px以上にする' \
  --browser-entry index.html --browser-config ../goal.json \
  --out ../app-factory --model local-coder
python3 scripts/setup-factory.py doctor ../app-factory
../app-factory/run browse
```

- `--browser-entry` は製品ルートからの相対パスです。`--check` と同時には指定できません。入口の不一致や未知の項目は初期化時に拒否します。設定を変更する場合は証跡と区別できるよう別の設定先を使います。
- `--browser-config` を省略すると、探索時のページエラーを検出します。保存失敗など製品固有の要件は `invariant` で指定します。`after` はクリックする操作対象、`selector` は結果です。入力値には `value`、表示文言には `text`、要素の表示だけを調べるならどちらも省きます。
- `usability` は任意です。操作対象の大きさを指定する `minTarget`、ラベルを要求する `requireLabel: true`、完了までの操作数の上限 `maxActions` から一つ選びます。いずれも `invariant` の成立が前提です。上限はこの製品に対する管理者の判断です。
- ローカルの [Dexter-1](dexter.md) をクリックに使う場合だけ `--dexter ws://127.0.0.1:8765/ws` を追加します。接続先はループバック IP と明示ポートに限定します。ページの画像が指定先に渡るので、合成データのみで試してください。初期化や `doctor` は接続テストを行いません。`run browse` から実際の推論が発生します。

## 何を検証するか

1. 探索ワーカーがローカル統合先から追跡済みの Git オブジェクトを取り出し、一時領域で製品を操作します。未コミット変更や未追跡ファイルは読み込みません。初回の統合先は現在のコミットから作り、既存の統合先はそのまま使います。
2. 再現した操作列を製品の外の `browser-traces/` にハッシュ付きで保存します。操作名、件数、数値、症状だけをモデルへの観測情報に使います。ページの本文、スクリーンショット、入力値や生の例外を証跡に残しません。通常の開発・レビューには別途、許可した製品ファイル、期待動作、差分がモデルへ渡ります。
3. 変更前の独立したコピーで元の操作を再現します。候補でもその操作を行い、さらに新しいブラウザで探索し直します。操作対象を消して評価を回避する候補は通りません。操作数を減らす場合に限り、同じ最終操作と結果を満たす短い経路を認めます。
4. 統合後の巡回で保存した操作と新規探索が両方通ると同じ証跡が「再検証に合格」になります。新しいコミットで再発すると新しい報告が生まれます。

実行環境の不調、対象操作に到達できない場合、証跡の改変は成功扱いしません。`browser-traces/` は所有者だけがアクセスできる状態を保ちます。設定や証跡が壊れた場合はそのまま保全して原因を切り分けてください。

ビルド、外部 API、ログイン中のブラウザや実端末の操作には対応しません。Git 側の上限は通常ファイル8,192件、計64 MiB で、シンボリックリンクやサブモジュールを含む製品は対象外です。ブラウザに渡せる形式と上限は [探索ワーカー](explorer.md) に記載しています。探索範囲は予算と操作可能な UI に限られ、通過しても全機能の正しさまでは保証しません。信頼できる管理下の製品を、機密情報のない専用環境で実行してください。
