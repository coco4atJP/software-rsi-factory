# モデルをつないで、最初の 1 件を直す

Ubuntu / macOS で Git と Python 3.9 以上を用意し、Factory のルートで実行します。ソースからビルドする場合は Rust stable と C コンパイラを用意してください。Linux 配布アーカイブを展開した場合はビルドを省き、2 行目から実行します。モデルなしで仕組みを確認する場合は[オフラインデモ](closed-loop-demo.md)を使います。

```sh
cargo build --locked
python3 scripts/setup-factory.py init
```

対話式の最初の質問で Enter を押すと、時計のサンプルを選べます。画面で試す場合は `browser`（不具合）または `usability`（改善）を選びます。[Chromium の準備と試運転](browser-cycle.md)と[任意の Dexter 接続](dexter.md)を参照してください。既存製品の場合は Git ルートのパスを入力します。最後に表示されるコマンドは、その製品専用です。設定先には新しいディレクトリを指定してください。既存の設定は上書きしません。

**初期化と診断ではモデルを呼びません。** Pi のインストールを選んだ場合だけ npm からパッケージを取得します。作業を登録して `once`、`cycle`、`supervised` のいずれかを起動すると、対象ファイルの全文、期待する動作、共有を選んだ依頼内容や差分が設定先に送られます。外部 API の料金とデータの送信範囲を確認し、対象から秘密や個人情報を除いてください。

## 1. 時計でモデル接続を試す

Chat Completions 互換のサーバーを用意します。例えば、手元に llama.cpp と GGUF がある場合は、別の端末で次のように起動します。`/path/to/model.gguf` は実際のファイルに置き換えます。

```sh
llama-server -m /path/to/model.gguf --alias local-coder \
  --host 127.0.0.1 --port 18091 -c 8192 --temp 0
```

以下は対話入力を省略した例です。保存先を変更するときは、以降のコマンドでも同じパスを使います。

```sh
python3 scripts/setup-factory.py init --example clock --out ../clock-factory \
  --url http://127.0.0.1:18091/v1/chat/completions --model local-coder
python3 scripts/setup-factory.py doctor ../clock-factory

../clock-factory/run report
../clock-factory/run once
../clock-factory/run status
git -C ../clock-factory/clock diff main factory/integration
```

- `report` は「時間から分への換算が誤っている」という分類のサンプル報告を 1 件入れます。同じコマンドを繰り返しても件数は増えません。
- `once` は 1 回巡回します。候補が検査やレビューで差し戻されて `queued` になったら、もう一度 `once` を実行すると別の担当が試します。
- `merged` なら、ローカルの `factory/integration` のみに変更が入ります。時計の例では `return h * 100` が `return h * 60` などに変わります。検査は生成されたコードを実行せず、掛け算の構文木を確認します。等価でも異なる実装は不合格になる場合があります。
- `doctor` は設定・鍵の形式、実行ファイル、Git の対象、保護対象との重なりをオフラインで確認します。疎通やモデルの出力品質、検証プログラムの正しさは、実際の `once` で確認します。

### 画面、巡回、監視、監査をまとめて起動する

時計の設定を作った直後から、次の 1 コマンドで運転できます。上の `run report` と `run once` を使わずに画面から依頼する場合にも使えます。

```sh
../clock-factory/run supervised
```

1. 端末に表示された [ローカル画面](http://127.0.0.1:8787/) を開きます。ポートが使われているときは `run supervised --port 8788` のように指定します。
2. [依頼を作成・確認](operator.md) で `clock / unit` を選び、送信します。すでに修正済みなら再現試験だけで終了します。
3. Ctrl+C でまとめて停止します。4 プロセスのどれかが終了した場合も残りを停止します。DB、Git、監査の停止記録は残ります。

`supervised` では画面の応答を確認し、巡回を `--require-watch` で起動します。巡回は 2 秒、監視は 1 秒、監査は 15 秒間隔です。最初の監査と監視の許可が出るまで製品の処理は待機します。停止理由は設定先の `supervisor/audit.json`、`supervisor/permit.json` と [監査手順](audit.md) で確認できます。再起動時に古い許可を流用しません。

4 プロセスは同じ OS ユーザーで実行されます。ローカルの動作確認向けです。権限と書き込み先を分離する場合は [VM の運用手順](vm.md) と [独立監査の配置](audit.md) を参照してください。単独の `once` と `cycle` は常駐監視を要求しません。監査待ちや停止中の作業を単独モードで進めないでください。

## 2. 既存の Git 製品を接続する

同じ設定を使って、製品ごとに 1 つの作業ルートを作れます。次の例では `../clock` が既存の Git ルート、`../verify-clock` が製品の外にある独立した実行ファイルです。

```sh
python3 scripts/setup-factory.py init --repo ../clock --out ../clock-ops \
  --product clock --area clock --code unit --path src/time.py \
  --expected 'src/time.py の minutes(h) で時間を分に換算する。小数の時間数も扱えること。' \
  --check ../verify-clock --model local-coder

# 端末 1 でローカル画面を起動
../clock-ops/run dashboard

# 端末 2 で、依頼後に 1 回だけ実行
../clock-ops/run once
```

[ローカル画面](http://127.0.0.1:8787/) で対象ルートを選び、[希望する動作と受け入れ条件](operator.md)を指定して依頼します。画面も含めて継続運転する場合は単独の画面を Ctrl+C で閉じ、`../clock-ops/run supervised` を実行します。巡回だけを続ける場合は `../clock-ops/run cycle` を使います。運転中は同じ DB で `once` を重ねて実行できません。

- `--path` は 1 ファイルにつき 1 回指定します。対象は既存のコミット済み UTF-8 ファイルです。新規ファイル、削除、管理用コードなどは[対象外](delivery.md)です。未コミットの変更は送られません。
- `--check` は製品のクリーンなコピーで実行されます。標準入力は Issue を含む JSON です。再現時は終了コード 1、問題なしは 0、検査不能は 2 以上を返してください。変更前に問題が再現しない場合、モデルに修正を依頼しません。変更後は同じ検査に合格したものだけが次へ進みます。
- `factory/integration` がなければ現在の HEAD から作成します。既存の場合はその先端から続けます。いずれの作業ツリーでもこのブランチをチェックアウトしないでください。現在のブランチ、作業中のファイル、リモートは更新しません。
- 初期設定では、独立した検査、レビュー、等級判定、監視を通った低・中リスクの候補をローカルに自動統合します。全件確認する場合は実行前に設定先の `control/policy.toml` に `auto_product = false` を記載してください。[承認と停止](monitor.md)も参照してください。

検査で未信頼のコードを動かす場合は、別の権限と使い捨ての隔離環境を用意してください。初期設定は同じ OS ユーザーで動くローカル構成です。VM 常駐用の systemd サービス、自己改善の評価セット、GitHub への書き込み、本番配備は自動設定しません。[常駐構成と評価セット](cycle.md)に導入手順があります。

## 3. モデルの役割を選ぶ

以下は `init` に追加するオプションです。設定先はモデルごとに指定します。認証が必要なら、鍵の値を 1 行だけ保存した製品外の通常ファイルに `chmod 600` を実行し、ファイルのパスだけを渡します。URL はループバック IP の HTTP または HTTPS です。認証情報やクエリ文字列を URL に含めないでください。

| 役割 | オプション | 動作 |
| --- | --- | --- |
| 修正提案とパッチレビュー | `--model NAME --url URL --key-file FILE` | URL の既定値は時計の例と同じです。レビューも同じモデルを別の推論で呼びます。 |
| Pi で修正提案 | `--install-pi` または `--pi /path/to/pi` | 提案だけを Pi に切り替えます。モデル名・URL・鍵は開発用と共有します。 |
| 並列の修正提案 | `--peer-model NAME` | 開発用と同じ URL・鍵でモデルを 1〜3 件追加できます。引数はモデルごとに繰り返します。常駐時に追加ワーカーを再利用します。 |
| 変更の等級判定 | `--decision-url URL --decision-model NAME --decision-key-file FILE` | `/systemone` は Liquid 形式、`/decisions` は Gemini 形式です。省略時はローカル基準のみです。 |
| 判定保留時の監査 | `--audit-model NAME --audit-url URL --audit-key-file FILE` | Decision が明示的に `unknown` を返したときだけ呼びます。URL 省略時は開発用 URL・鍵を共有し、モデル名も省略すると開発モデルを使います。別 URL を指定した場合は鍵を引き継ぎません。 |
| 受付時の分類 | `--symptom save-failed` など | 同じ Decision モデルを受付にも使います。指定可能な分類は `init --help` にあります。 |

### Pi と追加の提案者を使う例

Node.js 22.19.0 以上と npm を用意します。Pi にはストリーミング対応の Chat Completions エンドポイントが必要です。`--install-pi` はリポジトリの固定版を新しい設定先にインストールします。個人用の Pi プロファイルには触れません。

```sh
python3 scripts/setup-factory.py init --example clock --out ../clock-pi \
  --model local-coder --install-pi --peer-model second-coder
```

`second-coder` は同じエンドポイントで利用できる別のモデル名です。追加順に境界値、互換性、状態遷移の不変条件に着目するように依頼します。同じモデル名も指定できます。Pi 単体で試す場合は `--peer-model second-coder` を外します。Pi はツールを使わず、指定ファイルに対する置換案を返します。詳しくは [Pi の実行範囲](runtime-adapters.md)を参照してください。

### Pi のハーネスを自律的に再設計する

固定版 Pi の失敗を観測し、提案前の計画や再考への分岐を組み替えます。初期化は一度だけ行います。初期状態は `stock` です。許可なしの `evolve` は記録された失敗から候補を作り、ローカルで評価するところまでです。

```sh
cfg=../clock-pi/pi.json
python3 scripts/harness-rsi.py --config "$cfg" init --state ../clock-pi/harness
python3 scripts/harness-rsi.py --config "$cfg" status
python3 scripts/harness-rsi.py --config "$cfg" evolve
```

自動採用を許可する場合は、次のコマンドで許可ファイルを作ってから、工場と別の端末で再設計処理を起動します。この例では **提案 1 件あたり最大 2 回の追加推論** が発生します。料金がかかる場合があります。追加推論を禁止する場合は `0` に変更します。

```sh
python3 scripts/harness-rsi.py --config "$cfg" grant --out ../clock-pi/graph-grant --max-extra-turns 2
python3 scripts/harness-rsi.py --config "$cfg" evolve --grant ../clock-pi/graph-grant --watch
```

[Pi の設計変更と復旧](harness-rsi.md)で評価基準、許可の取り消し、設計用モデルの接続方法を確認できます。

### 等級判定を別モデルに任せる例

```sh
python3 scripts/setup-factory.py init --example clock --out ../clock-graded \
  --model local-coder \
  --decision-url http://127.0.0.1:18092/v1/systemone --decision-model judge \
  --audit-url http://127.0.0.1:18093/v1/chat/completions --audit-model auditor
```

この例は 3 つのサーバーを事前に用意した構成です。パッチレビューでは実際の差分を確認します。等級用の 2 モデルに送るのは件数などの集計値だけです。通信失敗や不正な回答では監査モデルへ切り替えません。[等級の基準](grades.md)と[接続障害からの復帰](cycle-recovery.md)も参照してください。

設定ディレクトリの `loop.json` が巡回設定、`delivery.json` が統合先と実行ファイル、`adapter.json` が期待する動作、`chat.json` が開発用の接続先です。実行ファイルには絶対パスが入ります。Factory や設定先を移す場合は新しい場所に合わせ、接続先や対象の変更後は `doctor` を再実行してください。
