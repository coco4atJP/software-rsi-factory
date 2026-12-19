import assert from "node:assert/strict";
import test from "node:test";
import { execFileSync, spawn } from "node:child_process";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("..", import.meta.url));
let chromium;
try {
  ({ chromium } = await import(
    new URL("../tester/node_modules/playwright/index.mjs", import.meta.url).href
  ));
} catch {}

const systemChrome = process.env.FACTORY_TEST_CHROME || [
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  "/usr/bin/google-chrome",
  "/usr/bin/chromium",
].find(existsSync);

test(
  "dashboard polling refreshes reports, active issues and browser traces",
  { skip: chromium ? false : "install tester Playwright dependencies to run browser checks" },
  async () => {
    const factory = resolve(root, "target/debug/factory");
    const temp = mkdtempSync(join(tmpdir(), "factory-dashboard-live-"));
    const db = join(temp, "dashboard.sqlite3");
    execFileSync(factory, ["--db", db, "report"], { stdio: "ignore" });
    const { DatabaseSync } = await import("node:sqlite");
    const sqlite = new DatabaseSync(db);
    const insertIssue = sqlite.prepare(
      "INSERT INTO factory_issues(id,kind,area,code,state,evidence_ids,updated_at) " +
        "VALUES (?,?,?,?,?,?,?)"
    );
    const insertBoard = sqlite.prepare(
      "INSERT INTO swarm_board(run,origin,position,at,event,details) VALUES (?,?,?,?,?,?)"
    );
    const id = (n) => n.toString(16).padStart(64, "0");
    insertIssue.run(
      id(1), "product", "editor", "symptom-1", "needs-triage",
      '["evidence-1"]', "2026-01-01T00:00:00Z"
    );
    insertIssue.run(
      "f".repeat(64), "product", "editor", "retired-symptom", "inactive",
      '["evidence-2"]', "2026-01-01T00:00:00Z"
    );
    insertBoard.run("run-old", "harness", 1, "2026-01-01T00:00:00Z", "run_start", "{}");
    insertBoard.run("run-old", "harness", 2, "2026-01-01T00:00:01Z", "lane_done", "{}");

    const port = await new Promise((ok, fail) => {
      const socket = createServer();
      socket.on("error", fail);
      socket.listen(0, "127.0.0.1", () => {
        const value = socket.address().port;
        socket.close(() => ok(value));
      });
    });
    const server = spawn(factory, ["--db", db, "dashboard", "--port", String(port)], {
      stdio: ["ignore", "ignore", "pipe"],
    });
    let serverError = "";
    server.stderr.on("data", (chunk) => (serverError += chunk));
    let browser;
    const errors = [];
    try {
      const base = `http://127.0.0.1:${port}`;
      for (let attempt = 0; attempt < 100; attempt++) {
        try {
          const response = await fetch(`${base}/api/status`);
          if (response.ok) break;
        } catch {}
        if (attempt === 99) throw new Error(`dashboard did not start: ${serverError}`);
        await new Promise((resolve) => setTimeout(resolve, 50));
      }
      browser = await chromium.launch({
        headless: true,
        ...(systemChrome ? { executablePath: systemChrome } : {}),
      });
      const page = await browser.newPage();
      page.on("pageerror", (error) => errors.push(String(error)));
      // Simulate an older/independent server still sending inactive counts; the
      // client must not add them to the queue total either.
      await page.route("**/api/status*", async (route) => {
        const response = await route.fetch();
        const data = await response.json();
        data.issues.inactive = 99;
        await route.fulfill({ response, body: JSON.stringify(data) });
      });
      await page.goto(`${base}/`, { waitUntil: "load" });
      assert.equal((await page.locator("#kpi-queue").textContent()).trim(), "1");
      assert.equal(await page.locator("#issues-stack .ticket-card[data-kind]").count(), 1);
      assert.equal(await page.locator("#issues-pager a").count(), 0);
      assert.match(await page.locator("#processing-report-body").innerText(), /run-old/);

      assert.equal(await page.locator("#cycle-board").isHidden(), true);
      assert.equal(await page.locator("#capsule-label-1").textContent(), "—");
      // A live controller can start after the dashboard. Its board is distinct
      // from the older harness event history and should update without a reload.
      sqlite.exec(`
        CREATE TABLE cycle_status(id INTEGER PRIMARY KEY, summary TEXT);
        CREATE TABLE cycle_board(ticket TEXT, department TEXT, state TEXT, owner TEXT,
          expires_at INTEGER, attempt INTEGER, updated_at INTEGER, area TEXT, code TEXT);
        CREATE TABLE cycle_board_events(id INTEGER PRIMARY KEY, ticket TEXT,
          department TEXT, at INTEGER, event TEXT, owner TEXT, detail TEXT);
        CREATE TABLE cycle_changes(target TEXT, status TEXT, proposed TEXT);
        INSERT INTO cycle_changes VALUES('factory','needs-approval','private-mark');
        INSERT INTO cycle_changes VALUES('runtime','needs-approval','private-mark');
      `);
      const now = Math.floor(Date.now() / 1000);
      const cycle = {
        at: now, state: "running", point: "dispatch", permitted: true,
        feedback_version: 1, swarm_version: 2, topology_version: 3, factory_version: 4, runtime_version: 2,
        findings: 8, attempts: 6, failures: 2, merges: 4, pending: 2,
      };
      sqlite.prepare("INSERT INTO cycle_status VALUES(1,?)").run(JSON.stringify(cycle));
      sqlite.prepare("INSERT INTO cycle_board VALUES(?,'engineering','claimed','storage',?,2,?,'editor','symptom-1')")
        .run(id(1), now + 120, now);
      sqlite.prepare("INSERT INTO cycle_board_events VALUES(1,?,'testing',?,'finished','tester','private-mark')")
        .run(id(2), now);
      sqlite.prepare("INSERT INTO cycle_board_events VALUES(2,?,'feedback',?,'started','triage','private-mark')")
        .run(id(3), now);
      for (let n = 2; n <= 51; n++) {
        const kind = n === 2 ? "agent-tester" : n === 3 ? "friction" : "product";
        insertIssue.run(
          id(n), kind, "editor", `symptom-${n}`, kind === "product" ? "needs-triage" : "investigate",
          `["evidence-${n}"]`, "2026-01-01T00:00:00Z"
        );
      }
      insertBoard.run("run-new", "harness", 1, "2026-01-02T00:00:00Z", "run_start", "{}");
      insertBoard.run("run-new", "harness", 2, "2026-01-02T00:00:01Z", "lane_done", "{}");
      insertBoard.run("run-new", "harness", 3, "2026-01-02T00:00:02Z", "verdict", '{"verdict":"passed"}');

      await page.waitForFunction(
        () => {
          const report = document.querySelector("#processing-report-body");
          const pager = document.querySelectorAll("#issues-pager a");
          const kpi = document.querySelector("#kpi-queue");
          return (
            report?.textContent.includes("run-new") &&
            pager.length === 1 &&
            kpi?.textContent.trim() === "51"
          );
        },
        null,
        { timeout: 12000 }
      );
      const report = await page.locator("#processing-report-body").innerText();
      assert.match(report, /run-new/);
      assert.doesNotMatch(report, /run-old|learned|passed/);
      assert.match(report, /3 件/);
      assert.equal(await page.locator("#issues-stack .ticket-card[data-kind]").count(), 50);
      assert.equal(await page.locator("#issues-pager a").textContent(), "次の50件 →");
      assert.equal(
        await page.locator("#issues-pager a").getAttribute("href"),
        `/?after=${id(50)}`
      );
      assert.deepEqual(errors, []);

      await page.locator('[data-tab="swarm"]').click();
      assert.equal(await page.locator("#cycle-board").isVisible(), true);
      assert.match(await page.locator("#board-active").innerText(), /storage/);
      assert.match(await page.locator("#board-active").innerText(), /editor\/symptom-1/);
      assert.match(await page.locator("#board-events").innerText(), /テスト · tester/);
      assert.match(await page.locator("#board-events").innerText(), /フィードバック · triage/);
      assert.match(await page.locator("#board-approvals").innerText(), /Factory 1件.*実行基盤 1件/);
      assert.equal(await page.locator("#cycle-point").innerText(), "dispatch");
      assert.equal(await page.locator("#cycle-permit").innerText(), "許可");
      assert.equal(await page.locator('[data-cycle="factory_version"]').innerText(), "4");
      assert.equal(await page.locator('[data-cycle="runtime_version"]').innerText(), "2");
      assert.equal(await page.locator('[data-cycle="topology_version"]').innerText(), "3");
      assert.equal(await page.locator("#kpi-swarm").textContent(), "1");
      const state = await fetch(`${base}/api/status`).then((res) => res.json());
      assert.doesNotMatch(JSON.stringify(state), /private-mark/);
      assert.equal(state.cycle_board.departments.engineering.claimed, 1);
      sqlite.exec("UPDATE cycle_board SET expires_at=1");
      sqlite.prepare("UPDATE cycle_status SET summary=?")
        .run(JSON.stringify({ ...cycle, state: "paused", permitted: false, point: "boot" }));
      await page.reload();
      assert.equal(await page.locator("#cycle-board").isVisible(), true);
      assert.match(await page.locator("#board-active").innerText(), /募集中/);
      assert.doesNotMatch(await page.locator("#board-active").innerText(), /storage/);
      assert.equal(await page.locator("#cycle-permit").innerText(), "停止");
      for (const width of [320, 390, 1024, 1440]) {
        await page.setViewportSize({ width, height: 800 });
        for (const selector of ["body", ".brand", "#cycle-status", "#cycle-board", "#swarm"]) {
          const fits = await page.locator(selector).evaluate((el) => el.scrollWidth <= el.clientWidth + 1);
          assert.ok(fits, `${selector} overflow at ${width}px`);
        }
      }
      assert.deepEqual(errors, []);
      // A probe can be enabled after startup. Its status comes from recorded
      // runs, independently of the synthetic replay or the Swarm event log.
      await page.setViewportSize({ width: 1366, height: 768 });
      const flowHeight = () => page.locator(".flow-canvas").evaluate((el) => el.clientHeight);
      const before = await flowHeight();
      await page.locator("#browser-tab").click();
      assert.equal(await page.locator("#browser-empty").isVisible(), true);
      sqlite.exec(`CREATE TABLE cycle_browser_runs(id INTEGER PRIMARY KEY, at INTEGER, probe TEXT,
        area TEXT, code TEXT, state TEXT, detail TEXT, event_id TEXT)`);
      const record = sqlite.prepare(
        "INSERT INTO cycle_browser_runs(at,probe,area,code,state,detail,event_id) " +
        "VALUES(?,'private-mark','editor','save',?,?,?)"
      );
      const log = (state, reason, extra = {}, actions = ["fill", "click", "reload"]) => {
        record.run(now, state, JSON.stringify(state === "unavailable" ? {} : {
          reason, actions, steps: actions.length, states: 4, trace: "private-mark", ...extra,
        }), state === "improvement" ? "private-mark" : null);
      };
      for (let index = 0; index < 18; index++) log("passed", "ok");
      log("finding", "page-error", {}, Array(64).fill("click"));
      log("unavailable");
      log("improvement", "missing-label", { improvement: true, observed: 0, limit: 1 });
      log("verified", "extra-steps", { improvement: true, observed: 2, limit: 2 });
      log("improvement", "small-target", { improvement: true, observed: 24, limit: 44 });
      const runs = page.locator("#browser-history > li");
      await runs.nth(19).waitFor({ timeout: 12000 });
      assert.equal(await runs.count(), 20);
      assert.equal(await page.locator("#browser-empty").isHidden(), true);
      assert.equal(await flowHeight(), before);
      assert.match(await runs.first().innerText(), /改善候補/);
      assert.match(await runs.first().innerText(), /24px（目標 44px以上）/);
      assert.match(await runs.first().innerText(), /3 操作 · 探索 4 状態 · 新規報告/);
      assert.deepEqual(await runs.first().locator("ol li").allTextContents(), ["入力", "クリック", "再読み込み"]);
      assert.match(await runs.nth(1).innerText(), /再検証に合格/);
      assert.match(await runs.nth(1).innerText(), /2回（目標 2回以下）/);
      assert.match(await runs.nth(2).innerText(), /操作要素の名前.*なし/);
      assert.match(await runs.nth(3).innerText(), /検査できず/);
      assert.match(await runs.nth(4).innerText(), /不具合を検出/);
      assert.match(await runs.nth(5).innerText(), /異常なし/);
      assert.doesNotMatch(await runs.nth(5).textContent(), /再検証/);
      assert.doesNotMatch(await page.content(), /private-mark/);
      await runs.nth(4).locator("summary").click();
      assert.equal(await runs.nth(4).locator("ol li").count(), 64);
      for (const width of [320, 390, 1024, 1366]) {
        await page.setViewportSize({ width, height: 768 });
        for (const selector of ["body", ".hw-tab", "#browser-runs", "#browser-history"]) {
          const fits = await page.locator(selector).evaluateAll((els) =>
            els.every((el) => el.scrollWidth <= el.clientWidth + 1));
          assert.ok(fits, `${selector} overflow at ${width}px`);
        }
      }
      await page.reload();
      assert.equal(await page.locator("#browser-runs").isVisible(), true);
      assert.equal(await runs.first().locator("ol").isVisible(), true);
      assert.deepEqual(errors, []);
      // The investigation counter includes autonomous probes as well as
      // user friction reports. Its filter must show both sources.
      assert.equal(await page.locator("#sub-investigate").textContent(), "2");
      await page.locator("#sub-investigate").click();
      const visible = page.locator("#issues-stack .ticket-card:visible");
      assert.equal(await visible.count(), 2);
      assert.match(await visible.first().innerText(), /自動探索/);
      await page.locator('.filter-chip[data-filter="all"]').click();
      await page.locator("#issues-pager a").click();
      await page.waitForLoadState("load");
      assert.equal(await page.locator("#issues-stack .ticket-card[data-kind]").count(), 1);
      assert.equal(await page.locator("#issues-pager a").textContent(), "← 最初のページ");
    } finally {
      if (browser) await browser.close();
      if (server.exitCode === null) {
        const exited = new Promise((resolve) => server.once("exit", resolve));
        server.kill("SIGTERM");
        await Promise.race([exited, new Promise((resolve) => setTimeout(resolve, 2000))]);
        if (server.exitCode === null) {
          server.kill("SIGKILL");
          await exited;
        }
      }
      sqlite.close();
      rmSync(temp, { recursive: true, force: true });
    }
  }
);
