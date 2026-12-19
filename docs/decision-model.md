# オプトインのディシジョンモデル（System One）

`DecisionModel` は、Issue の難易度・脅威度・重要度を分類する差し替え可能な境界です。
既定の `Baseline` は常に `Unknown` を返して判断を保留し、モデル呼び出しは行いません。
明示的に設定したときだけ、`workers/issue_decision_model.py` が
**System One 形式**（状態（Liquid は `state`、Gemini は `input` テキスト）と
型付き質問 `questions` を POST し、
選択肢ごとの確率 `probabilities` と信頼度 `confidence` を回答として受け取る。自由文の
出力トークンは生成しない）でモデルに問い合わせます。

モデルはトリアージの助言だけを返し、実行・マージ・承認・リリースの権限を持ちません。
`serve` または [`cycle`](cycle.md) に分類モデルを設定すると、受信箱同期の際に分類結果をキューに保存します。

> **未検証の前提:** このVMには実プロバイダーのキーがまだなく、実接続は未検証です。
> リクエスト/レスポンス形状は Liquid / Gemini 両公式ドキュメントに合わせてあります
> （質問は `instructions` + `criteria`、Gemini は `input`、応答の `model`/`usage`/`type` 許容）。
> 残る未検証は実キーでの疎通と `confidence` の分布です。

## `serve` で受信箱のトリアージに使う

`serve` に3つのフラグをすべて指定すると、起動時に `RemoteTriage` を1回だけ構築し、
常駐ループの受信箱同期を `sync_with_model` 経由で実行します。

```sh
cargo build --locked
target/debug/factory --db /path/to/factory.sqlite3 serve \
  --runs /path/to/runs \
  --decision-config /path/to/operator/model.json \
  --decision-worker "$PWD/workers/issue_decision_model.py" \
  --decision-signal-map "$PWD/fixtures/decision-signals.toml"
```

- 3つのフラグは同時指定が必須です。指定しない場合は従来どおり `Baseline` で同期し、
  モデル呼び出しは一切行いません（Issue は `needs-triage` のままです）。
- `serve` の同期結果は `factory_issues.state` に永続化されます。設定したモデルの
  返したキュー（`prioritized-backlog`、`backlog`、`needs-scoping`、`needs-triage`）が
  そのまま Issue の状態になります。
- `issues` コマンドの `--decision-config` / `--decision-worker` / `--decision-signal-map`
  （と任意の `--decision-limit`）による `advisory` 注記も引き続き使えます。
  こちらは閲覧時の参考表示で、DB の `state` は変更しません。型名 `AdvisoryTriage` は
  `RemoteTriage` の互換エイリアスです。

## Worker の入出力（標準入力の JSON）

Rust の `RemoteTriage` は、マップ済みの製品 Issue について次の型付き JSON を
Worker の標準入力に書きます（全体で 4096 バイト以内、改行終端）。
設定読み込み時に、各シグナルについて件数上限の最長条件でシリアライズし、
4096 バイトを超えるマップは起動エラーとして拒否します。

```json
{
  "role": "issue-triage-v1",
  "area": "checkout",
  "code": "request-timeout",
  "symptom": "request-timeout",
  "detail": "Checkout request times out before payment confirmation; users cannot tell whether they were charged.",
  "recurrence": "several",
  "count": 2
}
```

- `area`・`code`・`symptom` は空でない文字列で 64 文字以内、`detail` は空文字列も許す
  文字列で 1024 文字以内です。`symptom` は `request-timeout`、`save-failed`、
  `navigation-failed`、`visual-mismatch`、`slow-response` のいずれかです。
- `recurrence` は件数区分で、1件は `single`、2〜9件は `several`、10件以上は `many` です。
- `count` は 1〜100000 の整数です。これ以外のキー・型・長さは不正入力として
  Worker が終了コード 20 で拒否します。
- `detail` が 1024 文字以内でも、JSON エスケープを含むリクエスト全体（改行込み）が
  4096 バイトを超える場合（4 バイト文字を 1024 個並べた場合など）は、設定読み込み時に
  「signal map detail makes the worker request too large」で拒否されます。

Worker は設定されたエンドポイントに、次の System One 形式の JSON を POST します。

```json
{
  "model": "d1.3",
  "state": {
    "area": "checkout",
    "code": "request-timeout",
    "symptom": "request-timeout",
    "detail": "Checkout request times out before payment confirmation; users cannot tell whether they were charged.",
    "recurrence": "several",
    "count": 2
  },
  "questions": {
    "difficulty": {
      "type": "choice",
      "instructions": "How much work is fixing this issue likely to take?",
      "criteria": {"small": "...", "medium": "...", "large": "...", "unknown": "..."}
    },
    "threat": {"type": "choice", "instructions": "...", "criteria": {"low": "...", "medium": "...", "high": "...", "unknown": "..."}},
    "importance": {"type": "choice", "instructions": "...", "criteria": {"low": "...", "medium": "...", "high": "...", "unknown": "..."}}
  }
}
```

Gemini の場合は同じ内容を `state` の代わりに `input` テキスト
（`key: value` の行形式）で送ります。状態には **`detail`（運用者が書いた症状の説明）を設計上含めます**。
`detail` には利用者の本文・個人情報・秘密情報・イベントID・生ログを書かないでください。
未マップの `area`/`code`・操作シグナル・報告文・画面・音声はモデルへ送りません。
`area`/`code` はマップに登録した固定の識別子だけです。

### 応答の解析と信頼度

Worker は公式形状の応答を受け付けます。トップレベルの `model` / `usage` と
各 answer の `type: "choice"` は許容し、それ以外の未知キーは拒否します。
`probabilities` は省略可能です。

```json
{
  "model": "d1.3",
  "answers": {
    "difficulty": {"type": "choice", "choice": "small", "confidence": 0.9, "probabilities": {"small": 0.9, "medium": 0.05, "large": 0.01, "unknown": 0.04}},
    "threat": {"type": "choice", "choice": "low", "confidence": 0.8, "probabilities": {"low": 0.8, "medium": 0.1, "high": 0.05, "unknown": 0.05}},
    "importance": {"type": "choice", "choice": "high", "confidence": 0.85, "probabilities": {"low": 0.05, "medium": 0.1, "high": 0.85, "unknown": 0.0}}
  },
  "usage": {"input_tokens": 123}
}
```

- `choice` は各質問の選択肢のいずれかでなければなりません。
- `confidence` は省略できます（省略時は `choice` をそのまま採用）。指定する場合は
  0〜1 の有限数で、**0.5 未満ならその項目を `unknown` に降格**します。
- `confidence` が範囲外・非数値、`probabilities` の形が不正、選択肢外の `choice`、
  未知のキー、トップレベルの重複キーなど構造的な不正があれば、Worker は終了コード 22 で
  失敗します。Rust 側はこれをモデル失敗として扱い、`Baseline` と同じ `Unknown` の
  保留判断（`classifier: "issue-triage-abstained-v1"`）にフォールバックします。この失敗は
  同期済みとしてカーソルを進めません（次回の同期で再試行します）。
- 通信エラー・タイムアウトは終了コード 21、設定・入力の不正は 20 です。
  Worker の HTTP タイムアウトは約4秒、Rust 側の Worker 期限は6秒で、標準入力・応答・
  信号マップはすべて上限付きで読みます。プロキシは使わず、リダイレクトも追いません。
- 成功時の Worker 出力は従来と同じ
  `{"source":"model","difficulty":"...","threat":"...","importance":"..."}` です。
  `Unknown` が `threat` または `importance` に残った Issue は `needs-triage` になります。

## プロバイダー設定（設定ファイルだけで切り替え）

モデル設定 JSON は `url`・`model` に加え、任意で `key_file`、`provider`、`auth` を持てます。
既存のチャット補完 Worker も同じ設定形式のまま動作します。

- `provider`: `liquid` または `gemini`（任意。形状は両者とも上記の汎用 System One 形式）
- `auth`: `bearer`（既定）または `x-goog-api-key`
  - `bearer` は `Authorization: Bearer <key>` を送ります。
  - `x-goog-api-key` は `x-goog-api-key: <key>` を送ります。
- `url` のパス末尾は `/chat/completions`・`/systemone`・`/decisions` のいずれかである
  必要があります。`http` は IP のループバックのみ、それ以外は `https` です。
- `key_file` は設定ファイルからの相対パスまたは絶対パスで、所有者のみ読める通常ファイル
  （`chmod 600`、権限に group/other ビットがないこと）に1行で保存します。
  キーをコマンドライン引数・リポジトリ・ログに書かないでください。

### Liquid d1

```json
{
  "provider": "liquid",
  "url": "https://api.liquid.ai/decisions/v1/systemone",
  "model": "d1.3",
  "auth": "bearer",
  "key_file": "liquid-key"
}
```

### Gemini Decision

```json
{
  "provider": "gemini",
  "url": "https://generativelanguage.googleapis.com/v1beta/decisions",
  "model": "gemini-decision-1",
  "auth": "x-goog-api-key",
  "key_file": "gemini-key"
}
```

接続先のデータ処理・費用・利用条件を確認してから外部 HTTPS を設定してください。
外部への推論リクエストは提供元の利用料・利用条件の対象です。

### この VM でのループバック中継

この VM では外部 HTTPS へ出るために egress proxy が必要ですが、Factory の Worker は
環境変数を消して起動され、HTTP クライアントもプロキシを使わずリダイレクトを追いません。
そのため、`url` にはループバック（`127.0.0.1`）の中継エンドポイントを指定します。

- Liquid 例: `http://127.0.0.1:39391/liquid/decisions/v1/systemone`
- Gemini 例: `http://127.0.0.1:39391/gemini/v1beta/decisions`

中継側が上流への HTTPS とプロバイダー認証を担当します。同梱の systemd unit
（`deploy/factory.service`）は `PrivateNetwork=true` なので、ループバック中継を
使う場合は運用者が unit の隔離設定を見直してください。

## シグナルマップ

運用者が `[[signal]]` で固定の `area`/`code` と症状分類、症状の説明を登録します。

```toml
[[signal]]
area = "checkout"
code = "request-timeout"
symptom = "request-timeout"
detail = "Checkout request times out before payment confirmation; users cannot tell whether they were charged."
```

- `area`/`code` は 1〜64 文字の小文字・数字・`-`・`_` の記号です。
- `symptom` は上記の固定語彙から選びます。
- `detail` は任意（既定は空文字列）で、1024 文字以内です。運用者が書いた症状の説明を
  モデルへ渡します。worker へのリクエスト全体が 4096 バイトに収まることも設定時に
  検証します。
- マップは 1〜64 エントリ、ファイル全体で 64 KiB 以内です。キーの重複は拒否します。
- 未マップの項目と操作シグナルはモデルへ送りません。

## キャッシュとカーソル

- `RemoteTriage` はプロセス内に
  `(area, code, recurrence bucket)` をキーとする決定キャッシュを持ちます。
  キャッシュするのは**モデルが正常応答した決定だけ**で、失敗・棄権（abstained）は
  キャッシュしません。同じ常駐プロセスで新しいイベントが同じ件数区分に増えた場合など、
  同じ入力を再分類するときに再課金を防ぎます。
- SQLite の `inbox_cursor` は `event_count`・`policy` に加えて `classifier` を保持します
  （既定 `abstaining-baseline-v1`）。`RemoteTriage` の `classifier_id()` は
  `issue-triage-systemone-v1:<sha256>` で、worker ファイル・モデル設定 JSON・
  シグナルマップ TOML の実内容から作ります。
  3つが現在のイベント数・ポリシー・`model.classifier_id()` と一致すれば同期を省略します。
- そのため、新しいイベントがなくても `Baseline` と `RemoteTriage` を切り替えると
  カーソルが変わり、全 Issue が再同期されます。provider / url / auth / model / detail や
  worker を変更して `serve` を再起動した場合も `classifier_id()` が変わるため、
  イベント数が同じでも再分類されます。
- 分類は書込みトランザクションの外で行い、読取スナップショットの
  `event_count`・`policy`・`classifier` が書込み時に変わっていれば破棄して取り直します。
  1件でも失敗・型不正（`Decision.classifier == "issue-triage-abstained-v1"`）があれば
  `inbox_cursor` を進めません。同じイベントのまま次の `serve` 巡回で再試行され、
  成功済みの判定はプロセス内キャッシュを再利用します。
  一部の判定だけが失敗した場合は完全同期のカーソルを消し、同一時点の分類結果を `inbox_partial_cursor` で記録します。
  `cycle` は失敗した報告のルートを保留したまま、[他のルートの処理](cycle-recovery.md)を進めます。
- 既存 DB に `classifier` 列がない場合は、DB を開くとき（および同期時）に既定値付きで
  `ALTER TABLE` して移行します。`DATABASE_VERSION` は 1 のままで、旧バイナリは追加列を
  検出しません。旧版へ戻す場合は更新前の DB バックアップを復元するか、新バイナリ停止後に
  `ALTER TABLE inbox_cursor DROP COLUMN classifier;` を実行してから旧版を起動してください
  （既存行は保持されます）。列を残したまま旧版を起動すると、旧 `sync` の
  `INSERT OR REPLACE INTO inbox_cursor VALUES (1,?,?)` が列数不一致で失敗します。
- 成功時の `Decision.classifier` は `issue-triage-systemone-v1`、棄権時は従来の
  `issue-triage-abstained-v1` です。`Baseline` の `classifier_id()` は
  `abstaining-baseline-v1` の既定実装を使います。

## Rust 側の境界

`JsonDecisionPort::decide<Input, Output>` は役割別の型付き JSON に再利用できます。
専用の入出力と未知時の扱いを用途ごとに定義し、承認や実行権限を応答に持たせないでください。
`RemoteTriage` は `DecisionModel` を実装し、`classifier_id()` を公開します。
