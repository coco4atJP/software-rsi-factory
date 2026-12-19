# テスター収録：送信 → 調査候補 → 素材の破棄

この経路は認証済みのテスター専用。通常ユーザーには配信せず、画面や音声を窓口のデータに混ぜません。

```text
認可済みテスター画面 → ブラウザで圧縮した短いクリップ → 同一サービスの一時領域
    → サーバーの分析担当が定型の所見を返す → FactoryのローカルIssue候補を確認 → 素材を削除
```

## 収録と保持

テスターが対象のタブを選んで開始します。画面全体・ウィンドウ・種類不明の共有は拒否。マイクは初期オフで、本人が別途許可した時だけ使います。システム音声・タブ音声・カメラは取りません。テスト専用のアカウントとダミーデータを使い、通知や他の人の声を含めないでください。

- 約30秒ごとに約10秒だけ収録し、ブラウザ標準のエンコーダーで圧縮します（映像目安1.5 Mbps、マイク64 kbps、1本6 MiBまで）。完成したクリップは1本ずつサーバーへ送ります。送信に失敗したら停止して画面に表示します。未完成のクリップは送信しません。1回の収録は最長5分です。
- 一時領域のクリップは、FactoryのIssue候補IDが発行されたと確認できたら削除します。残るのは分類された窓口・症状コードと照合用のIDだけ。録画、音声、未承認の文字起こしはIssueに貼りません。
- 失敗・確認待ちの素材も、サーバー受領から**既定1時間**で期限切れ。稼働中は最長1分間隔で掃除し、サーバー停止中のものは再起動時に掃除します。期限切れは分析に回しません。バックアップやログには素材を含めないでください。削除はファイルの削除で、ディスクの物理上書きではありません。
- 標準の `feedback-demo` はあくまで端末内の確認用です。端末内だけで録画を確認でき、サーバーへは送信しません。**実際に送るテスター画面では、下記の認証済みルートを明示的に設定**します。

## 製品に接続する

HTTPS（開発はlocalhost）のトップレベルのテスター画面に限定。ブラウザのサポートはデスクトップChromiumを想定します。ブラウザの共有選択をアプリから置き換えられないので、テスター本人が対象タブを確認します。[W3C Screen Capture](https://www.w3.org/TR/screen-capture/) と [MediaStream Recording](https://www.w3.org/TR/mediastream-recording/) を参照。

```js
import { mountTesterCapture } from "/assets/tester-capture.mjs";

const unmount = mountTesterCapture(document.querySelector("#tester-capture"), {
  endpoint: "/api/tester/clips",
});
// SPAの画面離脱時は unmount() で収録を停止する。
```

最初に製品側で、画面・音声をサーバーへ送ること、用途、期限を明示し、既存のテスターセッションに同意状態を保存します。通常のレポート画面とは分け、ブラウザが送る同意フラグだけを根拠にしません。テスター用CSPは同一オリジンの通信に限定します。標準のローカルデモでだけ `media-src blob:` が必要です。

```js
import { createTesterMediaInbox } from "./tester-media-node.mjs";
import { createLocalTesterIssueSink } from "./observation-node.mjs";

const inbox = createTesterMediaInbox({
  directory: "/run/factory-tester-private", // 管理者が製品サービス専用に設定
});

export const POST = inbox.makeRoute({
  origin: "https://test.example",
  authorize: async request => {
    const tester = await existingTesterSession(request);
    if (!tester || !(await hasCurrentRecordingConsent(tester))) return false;
    return await takeTesterUploadRateLimit(tester);
  },
});

const createIssue = createLocalTesterIssueSink({
  binary: "/opt/factory/factory",
  database: "/var/lib/factory/test.sqlite3",
  manifest: "/etc/factory/test-feedback.toml",
});

const stopProcessor = inbox.startProcessor({
  // 実運用では自組織で承認・接続した分析器。
  // { id, mime, bytes, signal, expiresAt } → { port, reason } または null
  analyze: analyzeTesterClip,
  createIssue,
});
// 終了時には stopProcessor() と inbox.close() を呼ぶ。
```

分析器は未同梱です。具体的なIssueの分析器（または人の判定）を接続するまでは、実素材の収集を有効にしないでください。テストでは固定の分析結果を使って、サーバーから実際のRustバイナリにIssue候補を作り、一時ファイルが消えるところまで確認します。外部の文字起こしやモデルには自動送信しません。GitHub Issueではなく、Factoryのローカル候補です。

一つの製品サーバープロセスで一時領域を管理し、共有ディレクトリを複数プロセスから使わないでください。領域はWeb非公開・サービス専用の0700、バックアップ対象外とします。排他的な処理、受付上限（64本、各6 MiB）、期限切れの掃除は同モジュールが担当。サーバー側でもボディサイズ・受信タイムアウトを設定してください。分析器は信頼済みの隔離環境で動かし、素材・コピーを別の保存先やログに残さず、期限や中断シグナルに従うようにします。

## 一般ユーザーとの区別

一般ユーザーからは従来通り、許可した窓口・選択肢・定型シグナルだけを受け付けます。画面・音声は収集しません。一般向けに将来スクリーンショットを許すなら、画面全体の記録ではなく対象UIだけを描き、入力欄・ID等を**端末で除外・マスク**して本人がプレビューした後に送る経路を分けます。マスク付き画面収集は未実装です。
