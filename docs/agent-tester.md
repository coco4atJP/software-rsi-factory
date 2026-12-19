# エージェントテスター（サンプル環境）

テスターは承認者でも修正担当でもなく、独立した観測元です。最初のシナリオは、架空のエディターで「下書きを入力 → 保存 → 開き直す」です。Chromium の専用プロファイルを毎回起動し、外部ページ・サイトの既存ログイン・ファイル・画面録画を使いません。

| モード | 操作の選択 | 合否の確定 |
| --- | --- | --- |
| `script` | 固定手順。モデルは使わない | 開き直した入力欄を独立に照合 |
| `model` | ローカルの OpenAI 互換モデルが、画面から得た少数の状態フラグをもとに次の許可済み操作を選ぶ | 同じ照合。モデルの「できた」は合否に使わない |

画面画像や自然言語のユーザー入力は送信せず、DOMから読み取った固定の状態だけを使います。これは画像を見て指を動かすモデルではありません。各実行は最大5操作、モデル応答は1回4.5秒まで、不正な操作・タイムアウト時は中断して調査候補を作りません。

## 実行

Node.js 22+、Playwright、Chromium と Rust の Factory バイナリが必要です。テスター用の依存だけ別にインストールできます。

```sh
cargo build --locked
npm ci --prefix tester --ignore-scripts
(cd tester && npx playwright install chromium)
node tester/agent-browser.mjs --mode script
node tester/agent-browser.mjs --mode script --fixture lost-draft \
  --db /tmp/example-editor-qa.sqlite3
```

`--chrome /path/to/chromium` で運用者が用意した Chromium も指定できます。正常ケースではIssueを作りません。`lost-draft` は保存できた表示だけが出て内容が消える**意図的な不具合入り対照**です。必ずデモ専用DBを使います。`--db` を指定しなければ結果のJSONを表示するだけです。指定すると失敗観測を `agent-tester` として記録し、同じ現象の人の報告とは別の `investigate` 行を作ります。外部Issue作成・マージ・リリースは行いません。

```sh
node tester/agent-browser.mjs --mode model --fixture healthy \
  --endpoint http://127.0.0.1:18091/v1/chat/completions --model local
target/debug/factory --db /tmp/example-editor-qa.sqlite3 issues
```

モデル接続先は明示されたループバックAPIのみです。任意URL、シェル、ブラウザ権限、監査資格情報はモデルに渡しません。常時稼働にはまだ接続しておらず手動実行です。`node tester/smoke.mjs` は実ブラウザとローカル模擬モデルAPIを使って両モードを比較します。

## Dexterを足す境界

[Dexter](https://github.com/Steelman-Labs/dexter) は上の運用のうち**画面操作**を置き換える候補です。上流の操作クライアントとMCPはmacOS専用なので、通常のLinux VMのテスターに必須にしません。専用Macセッションでテスト対象以外のアプリやデータから切り離し、入力やクリックは固定シナリオに制限し、操作後の観測とIssue判定には同じ独立チェックを使います。まだDexterの接続・実機動作は未検証です。
