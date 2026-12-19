---
name: factory-rehearsal
description: コード凍結前に、監視付きのローカル運転、工場の自己改善と撤回を既知の入力で確認する。
---

# 動作確認

リポジトリ直下で `cargo build --locked` を実行する。実データや外部 API は使わない。既存の DB やオペレーターの設定を初期化しない。

1. `python3 examples/closed-loop/demo.py` でノートを直す。最初はレビュー差し戻しを含む 2 試行、再発は 1 試行であることを確認する。
2. `python3 tests/recurrence-smoke.py` と `python3 tests/cycle-outage-smoke.py` で再発、部分障害、再起動、承認の再確認を試す。
3. `python3 tests/resident-swarm-smoke.py` で提案の同時実行と担当の再利用を確認する。`python3 tests/grades-smoke.py` で明示的な判断保留と通信障害を区別する。
4. 固定版 Pi が利用できる場合、`FACTORY_TEST_PI` に CLI の絶対パスを設定する。`python3 tests/setup-smoke.py`、`python3 tests/harness-rsi-smoke.py` を実行し、版の切替・撤回と元のモジュールが保たれていることを確認する。評価ではモデルの固定応答を使う。
5. `node --test tests/*.test.mjs` のブラウザ試験がスキップされていないことを確認する。テスト環境は [CI](../../../.github/workflows/rust.yml) に合わせる。`bash lean/check.sh` で証明と監視バイナリを照合する。

実際の推論品質を確認する場合は、利用が認められた手元のモデルに [導入ガイド](../../../docs/setup.md) の時計サンプルを接続する。操作画面から目標と受け入れ条件を送り、案ごとの検証結果、判定経路、統合先の差分を照合する。模擬応答と実モデル、ローカル統合と本番配布をそれぞれ区別して報告する。

## 画面探索とハーネスの構造変更

- `python3 tests/browser-cycle-smoke.py` で Chromium が下書き消失と小さい保存ボタンを別々に発見し、修正後に操作を再現することを確認する。
- `node --test tests/dexter.test.mjs` ではローカルの固定応答を使い、別のボタンや古いフレームをクリックしないことを確認する。実モデル試験を行う場合だけ隔離環境の `FACTORY_TEST_DEXTER` を指定する。
- `FACTORY_TEST_PI` を設定し、`python3 tests/pi-architecture-smoke.py` と `python3 tests/harness-evolution-smoke.py` で世代更新、予算、許可の失効、復旧を試す。固定応答と実モデルでの評価を区別する。
