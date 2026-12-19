# 既存のWebプロダクトに観測を後付けする

製品側に追加するのは **画面の埋め込みと、同一オリジンのPOSTルート1本**。製品の認証はそのまま使い、ブラウザからFactory VMやダッシュボードへ直接送らない。

```text
既存の画面 → 製品側の /api/observation → factory observe → SQLite
                                                          ↓
                                              常駐Factory → Issue候補
```

## 1. 観測する機能を選ぶ

[マニフェスト例](../fixtures/feedback.toml)をコピーし、製品名・機能の窓口ID・報告の選択肢を決める。製品ごとにDBを分ける。ブラウザには表示に必要な窓口ID・ラベル・選択肢だけを渡す。サーバー側のマニフェストを正とし、ブラウザが領域や発信元を指定することはできない。

## 2. 既存画面に組み込む

[ブラウザSDK](../adapters/observation.mjs)と、隣の [user-feedback.mjs](../adapters/user-feedback.mjs)・[browser-friction.mjs](../adapters/browser-friction.mjs)を自サイトの配信物に含める。依存パッケージやビルド方式の変更は不要。HTTPS（開発はlocalhost）で使う。

```js
import { createObservation } from "/vendor/factory/observation.mjs";

const observation = createObservation({
  ports: {
    save: { label: "保存について報告", reasons: { "save-failed": "保存できなかった" } },
  },
});

observation.mountFeedback(document.querySelector("#save-feedback"), "save");
```

報告だけなら画面側の変更はここまで。操作の詰まりも見たい場合のみ、製品側で用途を示した同意UIを用意し、許可された機能にフックを足す。

```js
observation.setInteractionConsent(userHasOptedIn === true);
saveButton.addEventListener("click", () => observation.press("save"));
// 保存処理が操作不能を検知したときだけ呼ぶ。
// observation.blocked("save");

// 同意の撤回時は observation.setInteractionConsent(false) を呼ぶ。
```

操作の収集は初期オフ。選んだボタンからの連打または操作不能を、種類・窓口ID・送信ごとのUUIDとして扱う。カーソル軌跡や個人識別子、入力値、ページURLはペイロードに入れず、サイト全体にリスナーを張らない。撤回するとブラウザ側は新規送信を止め、進行中の送信を中止する。到着済みのデータは取り消せない。保存期限・削除手順と同意のサーバー側管理は製品の運用で決める。操作の送信は補助機能なので、失敗しても製品の操作は止めない。

## 3. 製品のバックエンドに受け口を作る

NodeのWeb Request対応フレームワークでは [サーバーアダプタ](../adapters/observation-node.mjs)のハンドラーを `POST /api/observation` に登録する。下の例の認証・同意・レート制限には既存の処理を接続する。ブラウザから来る申告だけで同意済みと判断しない。

```js
import { createObservationRoute, createLocalObservationSink } from "./observation-node.mjs";

export const POST = createObservationRoute({
  origin: "https://app.example",
  authorize: async (request, kind) => {
    const session = await existingSession(request);
    if (!session) return false;
    if (kind === "interaction" && !(await hasCurrentObservationConsent(session))) return false;
    return await takeObservationRateLimit(session);
  },
  accept: createLocalObservationSink({
    binary: "/opt/factory/factory",
    database: "/var/lib/factory/app.sqlite3",
    manifest: "/etc/factory/app-feedback.toml",
  }),
});
```

これは製品サーバーとFactoryが同じホストにある場合の接続。Factoryには製品のログイン情報を渡さない。アダプタは固定引数でFactoryバイナリを起動し、入力だけを標準入力で渡す。DB・設定・バイナリはWeb配信ディレクトリに置かない。本番のサーバーにはリクエスト時間・ボディ上限も設定する。

Node以外ではフレームワークのルートで同等の認証・Origin確認・同意確認・レート制限をしてから、次のCLIに1件ずつ渡せる。リクエストの値をコマンド引数、環境変数やDBパスに使わない。

```sh
printf '%s\n' '{"kind":"feedback","id":"12345678-1234-1234-1234-123456789abc","port":"save","reason":"save-failed"}' |
  factory --db /var/lib/factory/app.sqlite3 observe --manifest /etc/factory/app-feedback.toml
```

操作シグナルは `{"kind":"interaction","id":"<uuid>","port":"save","code":"blocked-action"}`。許容値は `blocked-action` と `repeated-press` のみ。Factoryは1 KiBまでの厳密なJSONを受け付け、余分な項目やマニフェスト外の窓口を拒否する。同じID・内容の再送は重複に数えない。

製品サーバーとFactory VMが別なら、製品バックエンドの `accept` に、運用側で用意する認証済みの転送を接続する。VMへの遠隔受付サービスはこのキットに含まない。ダッシュボードは引き続き読み取り専用で、受付先にはしない。

## 手元で確認する

同じディレクトリから個別のターミナルで起動する。

```sh
mkdir -p local-runs
cargo run --locked -- --db factory-rust.sqlite3 serve --runs local-runs
cargo run --locked -- --db factory-rust.sqlite3 feedback-demo
cargo run --locked -- --db factory-rust.sqlite3 dashboard
```

[報告デモ](http://127.0.0.1:8790/)で「保存できなかった」を1回送ると、[ダッシュボード](http://127.0.0.1:8787/)に分類待ちが出る。同意欄を有効にして操作不能のテストを2秒以上空けて2回押すと、別枠の「要調査」になる。操作シグナルは製品の不具合を確定する根拠ではない。デモのサーバーはループバック専用で、製品の認証は模倣しない。

実装の確認には `cargo build --locked && node tests/observation-smoke.mjs`。Nodeの受け口から実際のRust CLIとSQLiteに通し、製品報告・操作シグナルが別のIssue候補になることを確認する。

## さらに観測窓口を広げる

- **人からの報告:** マニフェストに画面別の窓口を追加できる。付属例には「保存」「書き出し」に加え、操作の分かりづらさ・遅さ・機能要望などの全体窓口を含めた。自分の設定を `factory feedback-demo --manifest ./my-product.toml` で試せる。
- **製品のサーバー側で分かる失敗:** マニフェストの `[runtime]` に窓口別コードを登録し、アプリの決まった失敗分岐からだけ送る。生ログ、例外メッセージ、スタックトレース、リクエスト内容は送らない。ブラウザのPOSTルートではこのソースを名乗れない。
- **テスターの音声・画面:** 通常の運用データとは別の[テスター収録](tester-capture.md)。認証付きの一時受付に送る。FactoryのDBやIssueには音声・動画を残さない。

```toml
[runtime]
save = ["save-timeout", "write-rejected"]
export = ["render-budget"]
```

サーバー内で `createLocalRuntimeObserver({ binary, database, manifest })` を一度作り、該当の確定した失敗分岐で `recordRuntime({ id, port: "save", code: "save-timeout" })` を呼ぶ。IDは失敗ごとのUUID。再送は同じIDにする。失敗しても補助機能なので製品の結果は変えない。非Node製品では同じJSONを `factory --db <db> observe-runtime --manifest <configured-file>` の標準入力に渡せる。設定外コード・追加フィールドは拒否される。
