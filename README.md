# Software RSI Factory

> **審査員賞受賞ありがとうございます。**
>
> 武蔵野大学学部内ハッカソン（2026年12月）にて審査員賞をいただきました。ハッカソン提出時点の記録は [coco4atJP/MU-Hackathon-26.12](https://github.com/coco4atJP/MU-Hackathon-26.12) に凍結保存し、継続開発はこのリポジトリで行います。
>
> ライセンスは [Apache-2.0](LICENSE) です。

https://github.com/user-attachments/assets/6e5a68a3-1499-4add-924b-69b1e492f4ec

[MP4を開く（30秒・音声あり）](launch-pv/out/software-rsi-factory-launch.mp4) · [制作・クレジット](launch-pv/README.md)

**製品を直す。直し方も、次の仕事に向けて改善する。**

Software RSI Factory は、利用者から届いた要望や、実際に製品を操作して見つけた不具合・改善点を、複数のエージェントが修正・検証する開発基盤です。工場は失敗の記録を使ってテスト手順や担当選びを見直し、Pi が修正案を作るまでの処理も組み替えます。改善案の採用は、エージェントとは別の監視・監査のもとで行います。

## 工場はどう動く？

![工場の2つのループ。製品：報告・依頼から調査と修正を行い、独立検証を経てローカルに統合。工場：差し戻しや再発の記録からテスト手順や担当選びを見直し、評価・承認して次の巡回へ。](docs/factory-flow.png)

ノートの下書きが消えるデモでは、最初の修正が別の下書きを上書きするため差し戻されます。初回は修正に **2試行**。同じ不具合が再発すると、最初から保存担当が引き受けて **1試行** で直します。PVはこのデモをもとにした再構成です。

## 画面から改善点を見つける

保存には成功していても、保存ボタンが小さすぎたらどうなるでしょうか。下の例では工場が Chromium で入力・保存・再読み込みを試し、保存内容とボタンの大きさを調べます。Node.js 24 と npm に加えて、下記のビルド環境を使います。

```sh
cargo build --locked
npm ci --prefix tester --ignore-scripts --no-audit --no-fund
tester/node_modules/.bin/playwright install chromium --only-shell
python3 scripts/setup-factory.py init --example usability --out ../notes-factory --model local-coder
../notes-factory/run browse
```

`small-target` と実測値 20、目標値 44 が出れば検出成功です。この試行では開発モデルを呼びません。下書きが消える不具合の例は `--example browser` と別の保存先を指定します。

[開発モデルを接続](docs/setup.md)して `../notes-factory/run supervised` を起動すると、再現した課題を Issue にし、修正候補と統合後の製品を再検査します。操作画面の「画面探索」で改善前後を確認できます。[既存の静的 Web 製品をつなぐ](docs/browser-cycle.md) · [Dexter-1-0.8B でクリックする](docs/dexter.md)

## モデルをつないで動かす

Ubuntu / macOS で Rust stable、C コンパイラ、Git、Python 3.9 以上を用意します。Pi を選ぶ場合は Node.js 22.19.0 以上と npm も使います。

```sh
cargo build --locked
python3 scripts/setup-factory.py init
```

最初の質問で Enter を押すと時計のサンプルになります。既存製品を選ぶ場合は Git ルートと、製品の外に置いた独立テストを指定します。あとは Chat Completions の URL、モデル名、必要な場合は鍵ファイルの場所を入力します。Pi の欄で `install` を選ぶと固定版を導入します。

時計サンプルを既定の場所に作った場合は、次のコマンドで設定を点検し、監視・監査・工場・操作画面を起動します。

```sh
python3 scripts/setup-factory.py doctor ../clock-factory
../clock-factory/run supervised
```

[操作画面](http://127.0.0.1:8787/) で「依頼を作成・確認」を開き、例えば「小数の時間を分に換算したい」「1.5 時間が 90 分になる」と入力します。共有に同意した希望と受け入れ条件は作業担当に届き、手元用メモはローカルの受付履歴に残ります。実行時は設定したモデルへ対象ファイルや差分を送ります。外部 API では利用料が発生する場合があります。

- [API・Pi・Decision Model の導入](docs/setup.md)と[画面からの依頼](docs/operator.md)
- [常駐ワーカーの並列提案](docs/resident-swarm.md)と[変更の等級判定](docs/grades.md)。設定した Decision Model が判断を保留した時だけ、監査用 LLM を呼びます。
- [Pi 本体の改修と撤回](docs/harness-rsi.md)。失敗に応じて[計画・提案・批評・再考の分岐](docs/pi-architecture.md)を自動設計します。追加推論の上限と採用許可を設定すると、新旧の比較に合格した版を次回から使い、連続失敗時には自動で戻します。

統合先はローカルの `factory/integration` までです。GitHub への自動マージや本番配布には接続していません。手元の一括起動は同じ OS ユーザーで動きます。[権限を分離した常駐構成](docs/cycle.md)は別途用意してください。

## オフラインデモを試す

このデモは固定ワーカーで修正・レビューを再現し、実モデルには接続しません。必要なものは Ubuntu / macOS、Rust stable、Cコンパイラ、Git、Python 3 です。

```sh
cargo build --locked
python3 examples/closed-loop/demo.py
```

[デモの詳細・ダッシュボードでの確認](docs/closed-loop-demo.md)。このサンプルは本番デプロイや汎用的な性能測定を行いません。

**実モデルで動かす場合**は、Pi や Decision Model の接続先・モデルを設定し、必要に応じて API キーなどの認証を用意します。[実モデルの接続手順](docs/setup.md)

## 詳しく見る

- **つなぐ**：[既存プロダクトへの導入](docs/integration.md) · [常駐運用・モデル接続](docs/factory-execution.md)
- **使う**：[ダッシュボードから工場に作業を依頼](docs/cycle.md#ダッシュボードから作業を依頼)
- **仕組みを読む**：[実行基盤の自己改修](docs/runtime.md) · [独立監査](docs/audit.md) · [Leanによる検証](docs/proofs.md)
- **開発に参加する**：[開発ガイド](CONTRIBUTING.md)

MU Hackathon 26.12。 [既存のSoftware RSI Factory](https://github.com/coco4atJP/software-rsi-factory/commit/50239e49faa142b0e37c2829e7aecf20437dc8d3) をもとに Rust で実装しました。
