# Chromium で製品を操作し、不具合と改善点を探す

Factory は製品の HTML を Chromium で開きます。表示された入力欄やボタンから次の操作を選び、画面の変化を追います。運用者が指定するのは入口と成功条件です。操作手順を書かずに、画面から見つけた経路を修正前後で検証できます。

対象は **ローカルで完結する静的 Web 製品** です。サーバー API、外部 CDN、ログイン済みブラウザー、OS のデスクトップ操作には対応していません。候補コードをブラウザーで実行するため、秘密や実データを含まない製品を隔離環境で試してください。

## 最初の 1 件を観察する

[セットアップ](setup.md)のビルドを済ませ、Factory のルートで実行します。Node.js 24 を想定しています。利用できる Chromium がある場合はインストールを省き、初期化時に `--chrome /path/to/chromium` を指定できます。

```sh
npm ci --prefix tester --ignore-scripts
tester/node_modules/.bin/playwright install chromium
python3 scripts/setup-factory.py init --example usability --out ../notes-loop --model local-coder
../notes-loop/run browse
```

`browse` は観察だけを行います。この例ではモデルを呼ばず、作業の登録や製品の変更も行いません。下書きを入力し、保存ボタンを押し、再読み込み後も下書きが残ることを確認します。保存は成功しますが、ボタンの短辺が 20 CSS px で、運用者の目標の 44 CSS px を下回ります。結果の `browser` には次の値が含まれます。

```json
{
  "reason": "small-target",
  "actions": ["fill", "click", "reload"],
  "improvement": true,
  "observed": 20,
  "limit": 44
}
```

`--example browser` を別の設定先で使うと、保存したはずの文面が再読み込みで失われる不具合を試せます。判定は `invariant` になります。実際にモデルで修正を試す場合は、[巡回と独立検証](browser-cycle.md)を参照してください。

## 自分の製品に成功条件を設定する

`init` で `--browser-entry index.html` と `--browser-config` に続けて下記の JSON ファイルのパスを指定します。製品を変更するエージェントの編集範囲から、このファイルを外してください。

```json
{
  "maxSteps": 6,
  "settleMs": 75,
  "reload": true,
  "invariant": { "after": "#save", "selector": "#draft", "value": "Factory QA" },
  "usability": { "minTarget": 44 }
}
```

- `invariant.after` は完了のきっかけになる要素、`selector` は結果を確認する要素の CSS セレクターです。それぞれ 1 件に絞ってください。対象が表示され、`value` は入力値に、`text` は前後の空白を除いた表示文に完全一致すれば成功です。両方とも省くと表示だけを確認します。両方の指定はできません。
- `reload` は成功条件を判定する前に再読み込みします。既定は `false` です。リロードをまたぐ保存の検査に使えます。
- `invariant` を省くと、操作で起きる未処理の JavaScript 例外だけを探します。`reload` と `usability` には成功条件が必要です。
- `maxSteps` は 1 回の探索に使う操作数の上限です。既定は 12、範囲は 1〜24 です。行き止まりから別の経路をたどるための操作と再読み込みも数えます。`settleMs` は各観察の前に待つ時間で、既定は 75 ミリ秒、範囲は 0〜350 です。
- `usability` は省略可能です。指定する場合は次のうち 1 種類を選びます。目標は製品ごとの運用基準です。

| 設定例 | 結果の `reason` | `observed` の意味 | 合格条件 |
| --- | --- | --- | --- |
| `{"minTarget":44}` | `small-target` | 操作直前の対象の外接矩形の短辺を CSS px で切り捨てた値 | 目標以上。目標は 1〜256 |
| `{"requireLabel":true}` | `missing-label` | 対象のアクセシビリティツリーで名前を確認できたら 1、できなければ 0 | 1 |
| `{"maxActions":3}` | `extra-steps` | 完了操作までの操作数。検証のための再読み込みを除く | 目標以下。目標は 1〜`maxSteps` |

先に機能の成否を確認します。ボタンを拡大しても保存が壊れていれば `finding` になります。名前の検査は Playwright の ARIA スナップショットを使った簡易チェックです。アクセシビリティ全体の適合性を保証するものではありません。

## 探索と再現の仕組み

1. 1280 × 800 の新しいブラウザー環境をオフラインで開き、操作できる要素、URL、展開状態などの変化を記録します。未訪問の対象と入力操作を優先し、行き止まりでは新しい環境で分岐点までの操作を再現します。
2. 空の欄には原則 `Factory QA`、メール欄には `factory@example.invalid`、数値欄には `2`、URL 欄にはテスト用の URL を入れます。選択欄では未選択で値のある選択肢を選び、未チェックの欄をオンにします。ボタンと同一オリジン内のリンクも操作します。パスワード欄、ファイル入力、決済や削除を示す一部の操作は除外します。
3. 未処理の例外、成功条件の違反、達成済みの機能に対する改善点の順に判定します。発見した問題は、保存領域を引き継がない別のブラウザー環境で再現を確認します。再現しない例外や測定値の変動は `instability` として保留します。
4. 修正候補では記録した操作を再実行し、巡回側で新たな探索も行います。要素の識別には種類と `id`、`data-testid`、`name`、同種の要素の出現順を使います。ラベルの変更だけで再現できなくなることを避けるため、表示名は識別子に含めません。並び替わる要素には固定 ID を付けてください。
5. `extra-steps` では不要な操作を 1 つずつ省いて試します。追加検証の予算は計 24 操作で、最短経路を保証しません。修正後は元の経路が残っていれば機能を確認したうえで、同じ完了対象と成功条件を満たす短い経路を再探索します。ほかの改善項目では操作列そのものの一致を求めます。

`passed` が示すのは、限られた操作の範囲で条件を満たしたことです。画面全体の網羅や、サーバー側の保存は確認していません。例えば入力値が固定なら、同じ固定値を返すだけの実装でも通り得ます。独立したレビューと製品のテストを併用してください。

## 単体で検証する

下記は先ほど作成したノート製品のファイルを直接読みます。上の JSON を Factory のルートの `goal.json` に保存した例です。通常の巡回では [browser_probe.py](../workers/browser_probe.py) が対象リビジョンを別のディレクトリに展開し、証跡を管理します。

```sh
work=$(mktemp -d)
node tester/explorer.mjs --config "$PWD/goal.json" --validate
node tester/explorer.mjs --config "$PWD/goal.json" \
  --root "$PWD/../notes-loop/notes" > "$work/record.json"
node tester/explorer.mjs --config "$PWD/goal.json" \
  --root "$PWD/../notes-loop/notes" --replay "$work/record.json"
```

- 単体実行の `entry` は製品ルートからの HTML の相対パスで、既定は `index.html` です。Chromium は設定の `chrome`、環境変数 `FACTORY_TEST_CHROME`、Playwright の既定の順に選びます。設定ファイル、製品ルート、再現記録には絶対パスを使います。`--validate` は設定の型と値の範囲を調べます。CSS セレクターの解釈と Chromium の起動確認は探索時に行います。
- 終了値 0 でも `state` が `finding` なら機能上の不具合、`improvement` なら改善目標の未達です。`passed` は今回の検査を通過した結果です。`actions` は再現対象の操作列、`coverage` はその探索で観察した状態数と操作数です。分岐を試すと操作列より実行数が増えます。
- `policy` は検査設定、`proof` は設定と操作列、判定、例外や計測値を照合するハッシュです。ページ本文、入力値、例外メッセージ、画像を標準出力に含めません。ハッシュは署名ではありません。記録と設定は運用者側で管理してください。
- 終了値 2 と `unavailable` は検査不能を表します。`no-controls` は操作可能な要素なし、`no-coverage` は操作の証拠不足や目標への未到達、`missing-target` は再現対象の消失など、`blocked-request` は通信や読み込みの拒否です。これらを成功や再現済みの不具合として扱いません。

## 隔離範囲と上限

[explorer.mjs](../tester/explorer.mjs) は HTML、JavaScript、CSS、JSON、画像、フォントなど対象の静的ファイルをメモリーに読み、仮想オリジン `https://product.factory.invalid/` の GET にだけ応答します。ドットで始まる項目、`node_modules`、シンボリックリンクは配信せず、複数のハードリンクを持つ配信対象は拒否します。上限は 4,096 項目、深さ 16、1 ファイル 8 MiB、合計 32 MiB、1 画面 256 個の操作対象です。通常の実行時間上限は 20 秒です。ブラウザーを起動できないときは `browser-start-failed`、ページの読み込みが時間切れになったときは `navigation-timeout` として、製品の判定を保留します。

明示的に [Dexter](dexter.md) を選んだ場合だけ、クリック位置の推定にブラウザーの表示画像とボタン名を使います。初期化時は `--dexter ws://127.0.0.1:8765/ws`、単体実行時は設定の `dexter` に同 URL を指定します。接続先は明示したポートと `/ws` を持つループバック IP に限ります。時間上限は 90 秒です。接続や推定が失敗した場合は `dexter-unavailable` として保留し、通常クリックへの自動切り替えは行いません。

外部リクエストの制限とブラウザー環境の分離だけでは OS を隔離できません。製品側のコードを信頼できない場合は、機密情報を置かず、外部通信を遮断した使い捨て VM で実行してください。
