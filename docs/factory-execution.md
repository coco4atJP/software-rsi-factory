# Factoryの実行・監査・リリース

> 新しい自律運転は [cycle の実行手順](cycle.md) を参照してください。以下の従来の `serve`、`pilot-serve`、分類デモの範囲と、`cycle` の監視・製品統合・自己改善の範囲は異なります。


## まず通す

```sh
cargo run --locked -- swarm-demo
cargo run --locked -- swarm-demo --auto-release
cargo run --locked -- swarm-demo --policy fixtures/delivery-policy.toml
cargo run --locked -- personas
```

デモには Git が必要です。GitHub、APIキー、VMは不要です。作業場所は一時ディレクトリ、台帳はメモリ上です。デモと実際のプロダクトを混同しないよう、出力の `mode` は `offline-fixture` としています。

「商品を2個取り除いても3個と表示される」という報告を起点に、再現担当・実装担当・検証担当が別名義で結果を引き継ぎます。担当は固定のデモ用プログラムで、モデル呼び出しではありません。最初の修正は回帰テストで落ち、同じ作業票の2回目でパスします。差分・テスト証跡・監査結果を確認し、一時リポジトリの `main` に実際に fast-forward します。標準では本番承認待ちです。`--auto-release` でも付くタグは同じ一時リポジトリ内に限られます。

## 1. 報告と作業票を分ける

報告は再分類されます。作業票は起票時点の報告ID・分類ポリシー・対象リビジョン・期待動作・対象パスを固定します。不合格は新規Issueにせず、結果を残して同じ作業票を再キューします。検証結果は試行・差分・テストスイートに結び付けます。

```sh
factory --db factory.sqlite3 collect < report.jsonl
factory --db factory.sqlite3 issues
factory --db factory.sqlite3 enqueue ISSUE_ID --base COMMIT_SHA \
  --expected '商品を2個取り除いたら残り1個と表示する' --path src/basket.rs
factory --db factory.sqlite3 work-order WORK_ORDER_ID
```

CLIの起票はローカル運用者向けです。ブラウザからの報告受付は起票・監査・マージ権限を持ちません。

## 2. 協調と独立監査

- 20種類のペルソナは担当の候補で、全員参加や固定リレーを強制しません。作業票の下で担当宣言・引き継ぎを記録でき、失敗時は試行単位で扱います。
- 監査の入力は対象リビジョン、差分、検証結果です。変更を起こしたエージェントには監査の権限を与えません。リスクの等級が設定したしきい値以上なら人の承認に回し、判定不能やスコープ外は自動で通しません。
- 権限、必須チェック、監査、リリースを制御する差分は等級に関係なく人の承認が必要です。規則と実行権限はSwarmの外側に置きます。監査結果、テスト結果、承認IDは信頼できる実行側から供給されることが前提で、Workerの自己申告には権限がありません。
- Factory自身の改善も提案・検証の対象ですが、Liveの評価・監査・権限ポリシーを同じSwarmが承認することはできません。既存のDreamingは候補作成までです。

## 3. マージと本番公開を分ける

| 段階 | 初期設定 |
| --- | --- |
| マージ | 低リスクかつ検証に通った変更は自動。プロダクトごとに承認制または禁止に切り替え可能 |
| 検証環境 | 承認対象と同じ成果物を検証する。デモ実装はローカルのスモークテスト |
| 本番 | 人がリリース候補を承認。許可した製品のみ自動出荷の対象 |
| 自動公開の枠 | 既定6時間、設定可能。新しい変更がなければバージョンを作らない |

承認は候補IDに紐づき、対象リビジョン、成果物、判定条件が変わった承認の流用を防ぎます。SQLite台帳では、1製品・1枠の候補を固定し、承認を候補間で使い回さず、配布済みリビジョンを再度含めません。配布要求の後でプロセスが停止した場合は、結果を照合するまで次の配布を止めます。実デプロイ先にも同じ候補IDで重複を防ぐ仕組みが必要です。

## 接続前に確認すること

このPRに含むのはローカル実行の縦切りと型付きの判定ロジックです。製品VM、モデルを使った実Swarm、外部の独立監査サービス、GitHub Appによる書き込み・本番デプロイは接続・稼働していません。ワークツリーはセキュリティ境界の代わりになりません。実運用を接続する際は、隔離されたWorker、監査主体と承認主体の識別、実行時権限とスコープの強制、競合時の再検証を別に確認します。

## 実プロセスで回すパイロット

```sh
cargo run --locked -- --db pilot.sqlite3 pilot-report
cargo run --locked -- --db pilot.sqlite3 pilot-run --worker workers/basket_solver.py
```

この入口では、本体がSQLiteの報告を読み、再現担当と修正担当を別々のプロセス呼び出しで起動します。標準の探索Workerは報告から候補ルールを選びます。独立検証のケースはWorkerに先渡ししません。たとえば「常に2引く」は元の報告を直しますが、何も取り除かなかった正常ケースを壊すため差し戻します。再実行時は、完了した作業票・マージ結果を再利用します。デモ製品だけが対象で、マージ先は一時Git、本番配布は無効です。

LLMを使う場合はオペレーターが別プロセスで llama-server を `127.0.0.1:18091` に立て、`--worker workers/basket_model.py` を指定します。Workerには固定されたサンプルの数値と検証失敗だけが渡り、入力からファイル、コマンド、ネットワーク宛先、マージ権限を指定できません。Worker実行ファイルとサーバーはオペレーターが管理してください。空の作業ディレクトリや狭いプロトコルは任意実行ファイルのOS隔離ではありません。実製品の自律運用・本番公開・ホスト停止後の任意ジョブ自動復旧はこのパイロットの対象外です。

```sh
llama-server -m /path/to/qwen2.5-coder-0.5b-instruct-q4_k_m.gguf \
  --host 127.0.0.1 --port 18091 -c 1024 -t 4 -ngl 0
# 別ターミナルで。solver版とは新しいDBを使う。
cargo run --locked -- --db model-pilot.sqlite3 pilot-report
cargo run --locked -- --db model-pilot.sqlite3 pilot-run --worker workers/basket_model.py
```

[公式Qwen GGUF](https://huggingface.co/Qwen/Qwen2.5-Coder-0.5B-Instruct-GGUF) と [llama.cpp b13171](https://github.com/ggml-org/llama.cpp/releases/tag/b13171) を使い、CPUで提案 → 独立検証の不合格 → 同じ作業票で再提案 → ローカルマージを確認済み。再現担当は算術の確定処理、LLMは候補ルールの提案だけを行います。モデルの出力は自由なコードではなく、サンプルの候補ルール名に限定しています。SQLiteのロックで同じDBの同時処理を止め、中断した試行を「テスト失敗」と混同せずに再開します。

## モデルを切り替えて接続する

提案担当のモデルは、ローカルの llama.cpp や OpenAI 互換のチャット補完エンドポイントに接続できます。Rust コントローラーと、Python 3 標準ライブラリだけの `workers/basket_chat_model.py` を使います。以前の固定ポート用 Worker もそのまま使えます。

VM 上で、運用者専用のディレクトリに次の `model.json` を作ります。URL はモデル名を含まない、実際のチャット補完エンドポイントです。

```json
{
  "url": "http://127.0.0.1:18091/v1/chat/completions",
  "model": "basket-local"
}
```

ローカル例は [llama-server](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md) を `llama-server -m /path/to/model.gguf --host 127.0.0.1 --port 18091 --alias basket-local` で起動します。外部プロバイダーは HTTPS を使い、必要なら `"key_file": "api-key"` を設定します。キーは設定ファイルと同じディレクトリの別ファイル（`chmod 600 api-key`）に１行で保存します。キーをコマンド引数、リポジトリ、ログに入れないでください。外部への推論リクエストは提供元の利用料・利用条件の対象です。プロキシとリダイレクトは使いません。

```sh
cargo build --locked
factory=./target/debug/factory
config=/absolute/path/to/model.json

# 実際にモデルを1回呼ぶ。DB・配布先は変更しない。
"$factory" model-check --worker workers/basket_chat_model.py --model-config "$config"

# 新しいDBで、モデルによる提案を既存の独立テストに流す。
"$factory" --db model-pilot.sqlite3 pilot-report
"$factory" --db model-pilot.sqlite3 pilot-serve \
  --reproducer workers/basket_solver.py --proposer workers/basket_chat_model.py \
  --model-config "$config" --staging-dir model-pilot-staging --window-seconds 5
```

接続チェックの成功は `model-connected` と表示します。通信・認証・不正な出力のエラーは失敗として停止し、固定ソルバーで成功したことにはしません。修正後は同じ DB・配布先・間隔で再実行できますが、試行上限に達した作業票は復活しません。送るのはサンプルの数値、候補名、独立テストの失敗例のみです。録画、実ユーザー報告、実製品のコードは送りません。モデルは候補名だけ返し、実行・監査・マージ・配布の権限を持ちません。モデルの応答形式は JSON の候補1件、ツール呼び出しなしです。

同梱の systemd サービスはネットワークなしのソルバー運用のままです。モデル接続を試す場合は上記の明示起動を使ってください。サンプルの成功は実製品へのコード修正や本番リリースを意味しません。


### API の応答だけを見る

同じ API 設定で短い合成プロンプトを送れます。512 UTF-8 バイトまで。DB や製品ファイルを読み込まず、ツールも実行しません。送信されるのは標準入力なので、外部 API へ送る場合は秘密や利用者データを入れないでください。

```sh
printf '%s\n' 'Reply with the single word Harbor.' |
  "$factory" model-prompt --worker workers/basket_chat_model.py --model-config "$config"
```

### 元の Swarm Harness から実モデルを実行する

Pi はビルドに埋め込まず、Factory から必要なときに子プロセスとして起動します。Node.js 22.19.0 以上と npm を用意した VM では、固定済みの依存を次の一回でインストールできます。別途準備した信頼済み Swarm Harness と専用 Pi 設定を参照し、API キーは生成する設定やリポジトリに書きません。

```sh
python3 scripts/pi-runtime.py install \
  --storage "$HOME/.local/share/factory/runtimes" \
  --harness /opt/swarm-harness/swarm-run.mjs \
  --agent-dir "$HOME/.config/factory/pi-agent" --model local/basket-local \
  --out "$HOME/.config/factory/swarm-model.json"
```

Pi は [MIT](../runtime/pi/LICENSE.Pi)。Factory リポジトリには固定バージョンと lockfile を含め、依存の配布物は npm から取得します。

#### Pi 更新は候補の検証と切り替えを分ける

`scripts/pi-runtime.py prepare-update` は、npm の最新安定版、または運用者が指定した版を確認し、現行より新しい場合だけ別ディレクトリへインストールし、バージョンと **元の Harness を通した実モデルの疎通** を検証します。モデルを1回呼ぶため、接続先の利用料が発生する場合があります。成功した候補にのみ `review.json`（バージョン・lockfile ハッシュ・疎通結果）と更新済み manifest/lockfile が残ります。

```sh
python3 scripts/pi-runtime.py prepare-update --version "$CANDIDATE_PI_VERSION" \
  --storage "$HOME/.local/share/factory/runtimes" \
  --harness /opt/swarm-harness/swarm-run.mjs \
  --agent-dir "$HOME/.config/factory/pi-agent" --model local/basket-local \
  --factory ./target/debug/factory
```

候補は自動で有効にしません。採用する場合は manifest/lockfile をレビューして取り込み、別名で新しい設定を生成してからサービス起動時の参照先を切り替えます。旧設定と旧版ディレクトリは残るので、戻すときは参照先だけを戻します。更新失敗で既存設定や稼働中プロセスを変更しません。`--version` を省くと npm の最新安定版を確認します。定期実行、自動マージ、本番への自動反映はまだ行いません。



Node.js、Pi CLI（検証は 1.10.0）、[元の Swarm Harness](https://github.com/coco4atJP/swarm-harness/tree/578b19a12fbc869d18dfcaff3e6c04dc10add575) の信頼済みコピーを VM に用意します。Pi のモデル設定と認証は専用ディレクトリに分け、他用途の認証・プラグイン・コンテキストを共有しないでください。事前に [Pi のモデル設定手順](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/models-configuration.md) で対象モデルを設定します。

Pi 1.10.0 は入力とは別に 4,096 トークンの余裕を見込むため、4,096 のコンテキスト設定では出力が1トークンに切り詰められます。ローカルの検証では、対応モデルと llama-server の両方を 8,192 トークンに設定（`--ctx-size 8192 --parallel 1`）し、Pi 側も `"contextWindow": 8192, "maxTokens": 128` と指定しました。

`swarm-model.json` の例：

```json
{
  "harness": "/opt/swarm-harness/swarm-run.mjs",
  "node": "/usr/local/bin/node",
  "pi": "/usr/local/bin/pi",
  "pi_agent_dir": "/var/lib/software-factory/pi-agent",
  "model": "local/basket-local"
}
```

```sh
swarm_config=/absolute/path/to/swarm-model.json
"$factory" model-check --worker workers/basket_swarm_model.py --model-config "$swarm_config"

"$factory" --db swarm-model-pilot.sqlite3 pilot-report
"$factory" --db swarm-model-pilot.sqlite3 pilot-serve \
  --reproducer workers/basket_solver.py --proposer workers/basket_swarm_model.py \
  --model-config "$swarm_config" --staging-dir swarm-model-staging --window-seconds 5
```

この経路はドライランではありません。元の Harness が一時作業領域でツール・拡張・MCPを無効にして読み取り専用の Pi の提案担当を1席起動し、応答と生成トークン数を返します。成功ステータスだけ、空の応答、未許可の候補では通りません。接続失敗と不正な応答は既存の失敗処理へ入り、代替ソルバーへの自動切り替えや本番公開はしません。Harness 側のコミット・マージは使わず、Factory が候補の独立検証とローカルの検証用成果物を管理します。試すのは固定サンプルのみで、複数席の自律運用、実製品、専用の OS サンドボックスまでを意味しません。元の Harness 自体と Pi 設定は信頼済みのものを使ってください。

## 自動で拾って、検証環境まで出す

専用DBを使い、まずターミナルを2つ開きます。Linux、Git、Python 3 が必要です。
ここで出すのはバスケット製品の **ローカル検証用成果物** です。

```sh
cargo build --locked
target/debug/factory --db pilot-ops.sqlite3 pilot-serve \
  --reproducer workers/basket_solver.py --proposer workers/basket_solver.py \
  --staging-dir pilot-staging --window-seconds 2 --poll-seconds 1
```

```sh
target/debug/factory --db pilot-ops.sqlite3 pilot-report
```

- 常駐側が報告を拾い、再現と提案を別プロセスで行います。提案役だけを既存のループバック用 `workers/basket_model.py` に変更できます。モデルを動かす場合は、上記の手動起動を使います。ネットワークなしの systemd サンプルはソルバーを使います。
- 書き換え可能なのは固定サンプルのルールだけです。コントローラーが候補を再構成し、独立したテスト結果と同じ差分であることを照合してからマージします。報告されたケースのほか、壊れていない操作も確認します。
- 最初にマージを確認した後、次に閉じた時間枠で結果ファイルを1件配置し、**配置先から読み戻した内容**で別のスモークテストを行います。本番候補は承認待ちになりますが、このコマンドには本番を承認・配布する経路はありません。
- ファイル配置だけ完了してコントローラーが落ちても、再起動時に元の配布枠と同じファイルを照合します。食い違いやファイル消失時は止まります。DB、配布先、間隔は同じ組み合わせで使います。既定は6時間です。デモから既定に戻すときは別DBと空の配布先を使います。
- `pilot-serve --once` は1回だけ進行を試みてその時点の状態を表示します。一般製品のコード修正、GitHub PR更新、外部モデルによる監査ではありません。

## Factory 自体を GitHub Releases に出す

この非公開の個人リポジトリで GitHub Environments の必須レビュアー機能に依存しないように、リポジトリ所有者本人が行う2つ目の手動実行を公開承認とします。新しいトークンや環境シークレットは不要です。

1. Actions → **Build Factory release candidate** → **Run workflow**。既定ブランチで新しい `factory-v0.1.0` 形式の版名を指定します。テスト済みの配布候補ができ、Summary に run ID・版名・コミット・SHA-256 が表示されます。この時点ではタグ・GitHub Release は作りません。
2. 所有者本人が Actions → **Publish tested Factory release** を既定ブランチで開き、確認した run ID・版名・SHA-256 を入力して **Run workflow**。ほかのアカウントからの実行や、別の経路で作られた候補、未完了の候補、期限切れの成果物は公開しません。
3. 指定した候補だけを再取得・再検査し、GitHub Releases に Linux x86_64 向けアーカイブを出します。途中で失敗したら同じ公開 run の失敗ジョブだけを再実行します。タグ・候補・配布ファイルが既存のものと違えば上書きせずに停止します。公開範囲はリポジトリの可視性に従い、既存の latest 指定は変更しません。

アーカイブを空の作業ディレクトリで展開した場合、VM手順の `target/release/factory` を同梱の `./factory` に読み替えます。
これは **Factory 本体の配布** です。既存製品への自動デプロイやVMへの自動更新は行いません。VM更新時は、セットアップ手順とバックアップを確認し、直前の配布物を残します。DB互換性がある場合は前のバイナリに戻せます。DB形式が変わった場合は停止して、旧バイナリとその版のDBバックアップをセットで復元します。
