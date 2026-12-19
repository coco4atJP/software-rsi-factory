# Dexter-1-0.8B でブラウザのボタンを押す

[SteelmanLabs/Dexter-1-0.8B](https://huggingface.co/SteelmanLabs/Dexter-1-0.8B) をクリックの実行役に使えます。探索ワーカーが現在の画面から次に試す操作を決め、Dexter に「保存ボタンをクリック」のような短い指示と Chromium の画像を渡します。モデルの返す座標でポインターを動かし、次の画像とカーソル状態を返します。クリック直前に対象が一致するかを検査します。

対象はテスト用ブラウザの 1280 × 800 の表示領域だけです。入力、チェック、選択、再読み込みは引き続き Playwright が担当します。ホストのマウス操作、ログイン、右クリック、ドラッグ、画面外の操作には使えません。等級の判定、改善案の評価、変更の許可は Dexter の担当外です。

## サーバーを起動する

Factory とは別のディレクトリで [公式サーバーの確認対象版](https://github.com/Steelman-Labs/dexter/tree/4a2471d2038ac2ad87668afea3c328f90b2ad069/src/server) を起動します。次は Linux と CUDA 向けの例です。uv、Python 3.13 と GPU が必要で、初回は依存関係とモデルを取得します。Factory の配布物には重みを含めません。

```sh
git clone https://github.com/Steelman-Labs/dexter.git
cd dexter
git checkout 4a2471d2038ac2ad87668afea3c328f90b2ad069
cd src/server
uv sync --locked
uv run --locked dexter-server serve --host 127.0.0.1 --port 8765 --device cuda:0
```

同一マシンの隔離した検証環境で、信頼できるサーバーを使ってください。接続先はループバックの IP とポートを明示した `ws://127.0.0.1:8765/ws` などに限ります。サーバーの認証鍵、リダイレクト、リモート URL には対応しません。LAN やインターネットに公開しないでください。**ページ全体の JPEG、ボタンのラベル、ポインターの状態がサーバーに渡ります。** 製品には合成データを使います。

## Factory から試す

[画面探索の導入](browser-cycle.md)に従って Chromium と依存関係を導入した後、Factory のルートで実行します。最初に実モデルで英字の Save ボタンを押す検査を行えます。これはソース版のテストです。

```sh
FACTORY_TEST_DEXTER=ws://127.0.0.1:8765/ws node --test tests/dexter.test.mjs

python3 scripts/setup-factory.py init --example browser --out ../notes-dexter \
  --model local-coder --url http://127.0.0.1:18091/v1/chat/completions \
  --dexter ws://127.0.0.1:8765/ws
../notes-dexter/run browse
```

既存の静的 Web 製品にも `--browser-entry` と `--dexter` を一緒に指定できます。`run browse` は画像を Dexter に渡すところまで実行します。開発モデルは呼びません。開発・レビュー用のモデルを準備し、`../notes-dexter/run supervised` を起動すると、発見、修正前の再現、候補の検証、統合後の再検証でも同じ接続先を使います。

## 検査不能になったら

- 公式の薄型クライアント用プロトコル 106、モデル名 `dexter-1-0.8b`、30 Hz、4 行の予測を対象にしています。版とアドレス、サーバーのログを確認します。
- ラベルが空、別のボタンを予測、応答が不正、モデルが操作不能と判断、時間切れの場合はクリックを中止します。1 回につき最大 12 回の予測を受け取り、接続は 80 秒、探索全体は 90 秒で打ち切ります。重い初回推論、小さい操作対象や言語によって成功率は変わります。
- 通信や推論の失敗は「検査不能」です。製品の不具合や検査合格には数えません。別のクリック方法への自動切替も行いません。通常の探索と比較する場合は `--dexter` を省いた設定を別に作成してください。
