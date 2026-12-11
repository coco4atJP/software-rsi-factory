# Software Factory と RSI の先行事例

| 一次資料 | 実践・提案 | このプロジェクトに持ち込むもの |
| --- | --- | --- |
| [StrongDM Software Factory](https://factory.strongdm.ai/) / [Principles](https://factory.strongdm.ai/principles) | コードを書くエージェントと外部シナリオを分け、依存サービスの模擬環境で再現可能な検証を回す。 | 本番データや権限なしで検証する。実運用の昇格判定は、提案側が変更できない評価セットへ移す。v0の合成fixtureは公開の回帰テストであって、隠し評価ではない。 |
| [OpenAI Harness Engineering](https://openai.com/index/harness-engineering/) | 人がユーザーフィードバックを受け入れ条件に変換。作業エージェントのつまずきから、ツール・ガードレール・ドキュメントの不足を改善。 | プロダクトの不具合と、工場の観測・再現・検証の不備を別々に記録する。 |
| [Agentic Harness Engineering (arXiv:2604.25850)](https://arxiv.org/abs/2604.25850) | コーディングエージェントの実行を観測し、編集可能な部品と各編集の予測を明示して、次の試行結果で確かめる研究。 | 工場側の提案に「何が良くなるか」を持たせ、現行との比較結果と戻し先を残す。論文結果はコーディング評価であり、製品リリースの安全性を確認したものではない。 |

RSIを「単に自動でPRを増やす」ことと区別する。**製品の利用から拾う信号**と**開発工程の失敗から拾う信号**を分け、後者を使って前者の検知や修正のやり方を改善する。改善対象はまず分類設定、将来的にはテスト用の観測や再現セットにも広げる。各変更で漏れ・誤統合・検証コスト・再発のどれを改善するのかを先に定義し、独立評価で悪化を確認する。本構想全体の新規性を主張するものではない。


## 安野貴博・みらいGBotのライブ開発（2026-11-27）

- [配信](https://www.youtube.com/live/hT2pg7H5IFA)・[公式ダイジェスト](https://www.youtube.com/watch?v=LwMT67eNkyg)の対象プロジェクト。[実装の説明とワークフロー](https://github.com/team-mirai/mirai-gbot/blob/main/docs/software-factory.md)では、Issueに `ready` → 実装 → PR → 別ジョブでレビュー・マージ判定。同じIssueを二重に回さず、独立したIssueは並列で進める。
- 速度は動画全体の長さではなく、[公開Actions](https://github.com/team-mirai/mirai-gbot/actions/workflows/claude-factory.yml)の実行開始記録と、各PR本文に記載されたrunリンクで照合した。2026-11-27の成功runと対応づけられたPR 21件では、run作成→PR作成が **最短46秒、中央値5分19秒、最長10分1秒**。マージ時刻がある10件ではrun作成→マージの中央値が **12分11秒**。失敗、取り消し、PRが作られなかった実行を含まないため、全投入の成功率やSLOではない。run作成前のIssue整理、マージ後の本番デプロイ・実際の利用確認も含まない。
- [PR #9](https://github.com/team-mirai/mirai-gbot/pull/9) は [run](https://github.com/team-mirai/mirai-gbot/actions/runs/45993075233) 作成から46秒でPR、1分43秒でマージ。[PR #116](https://github.com/team-mirai/mirai-gbot/pull/116) は [run](https://github.com/team-mirai/mirai-gbot/actions/runs/46002977403) 作成から1分25秒でPR、2分52秒でマージ。対照的に [PR #50](https://github.com/team-mirai/mirai-gbot/pull/50) はPRまで7分23秒、マージまで24分36秒。
- [Issue #94](https://github.com/team-mirai/mirai-gbot/issues/94) は、配信コメントを整理して「AI利用者役 → 別のAIで評価 → Issueの下書き」を提案している。これはDreamingに近い発想だが、このIssueの記録だけでは稼働を確認できない。

ここから採るのは、明示的な投入点、小さな変更の並列処理、レビューの分離。こちらでは `ready`、着手、PR、検証済み、マージ、実際のリリースの時刻を分け、待ち時間と作業時間を混ぜない。成功したPRの中央値だけではなく、投入総数・打ち切り・差し戻し・失敗も集計する。速度を上げても検証やリリースの承認は省かない。
