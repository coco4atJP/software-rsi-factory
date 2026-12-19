import assert from "node:assert/strict";
import { test } from "node:test";
import { execFile, execFileSync, spawn } from "node:child_process";
import { createServer } from "node:http";
import { mkdtempSync, rmSync, existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

const root = fileURLToPath(new URL("../", import.meta.url));
const factory = join(root, "target/debug/factory");
const run = promisify(execFile);
const playwright = new URL("../tester/node_modules/playwright/index.mjs", import.meta.url);
const chrome = process.env.FACTORY_TEST_CHROME || [
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  "/usr/bin/google-chrome", "/usr/bin/chromium",
].find(existsSync);
const listen = (server) => new Promise((resolve, reject) => {
  server.once("error", reject);
  server.listen(0, "127.0.0.1", () => resolve(server.address().port));
});

test("operator consent, worker and reviewer input, private history and bounded layout", {
  skip: existsSync(playwright) ? false : "install tester dependencies for Chromium checks",
  timeout: 60_000,
}, async () => {
  const { chromium } = await import(playwright);
  const dir = mkdtempSync(join(tmpdir(), "operator-live-"));
  const db = join(dir, "factory.sqlite3");
  const config = join(dir, "loop.json");
  const calls = [];
  const mock = createServer(async (req, res) => {
    let body = "";
    for await (const chunk of req) body += chunk;
    const data = JSON.parse(body);
    calls.push(data);
    const task = JSON.parse(data.messages[1].content);
    const answer = data.model === "propose" ? { edits: [{
      path: "storage.json", before: task.files["storage.json"],
      after: JSON.stringify({ persist: true, per_note: true }) + "\n",
    }] } : { approved: true };
    res.end(JSON.stringify({ choices: [{ finish_reason: "stop", message: { content: JSON.stringify(answer) } }] }));
  });
  let browser, ui;
  try {
    const endpoint = await listen(mock);
    const free = createServer();
    const port = await listen(free);
    await new Promise(resolve => free.close(resolve));
    execFileSync("python3", ["-B", "-c", `
import sys, json, shlex
from pathlib import Path
sys.path.insert(0,"examples/closed-loop")
import demo
folder=Path(sys.argv[1])
demo.setup(folder)
cfg=json.loads((folder/"loop.json").read_bytes())
cfg["probes"]=[]
demo.write_json(folder/"loop.json",cfg)
demo.write_json(folder/"adapter.json",{"propose":"propose.json", "review":"review.json",
    "expectations":{"editor/draft-lost":"Preserve separate notes."}})
for role in ("propose","review"):
    demo.write_json(folder/(role+".json"),{"model":role,"url":"http://127.0.0.1:"+sys.argv[2]+"/v1/chat/completions"})
    args=[sys.executable,"-B",str(Path("workers/delivery_model.py").resolve()),"--role",role,"--config",str(folder/"adapter.json")]
    (folder/(role+".py")).write_text("#!/bin/sh\\nexec "+shlex.join(args)+"\\n")
`, dir, String(endpoint)], { cwd: root });
    const tick = async () => JSON.parse((await run(factory,
      ["--db", db, "cycle", "--once", "--config", config], { timeout: 20000 })).stdout);
    await tick();
    ui = spawn(factory, ["--db", db, "dashboard", "--cycle-config", config, "--port", String(port)]);
    const url = "http://127.0.0.1:" + port;
    const api = url + "/api/operator-requests";
    for (let i = 0; i < 80; i++) {
      try { if ((await fetch(api)).ok) break; } catch {}
      await new Promise(resolve => setTimeout(resolve, 50));
    }
    const privateNote = "memo-local-only";
    const directions = { desired_behavior: "ノートを別々に保存 <test>", acceptance_criteria: "2件を保存後に再表示" };
    const input = { area: "editor", code: "draft-lost", note: privateNote, id: "a".repeat(32) };
    const post = data => fetch(api, { method: "POST", headers: { Origin: url, "Content-Type": "application/json" },
      body: JSON.stringify(data) });
    for (const bad of [
      directions, { share_with_workers: true, acceptance_criteria: "x" },
      { ...directions, share_with_workers: true, desired_behavior: "x".repeat(501) },
      { ...directions, share_with_workers: true, grant: true },
    ]) assert.equal((await post({ ...input, ...bad })).status, 422);
    browser = await chromium.launch({ executablePath: chrome, headless: true });
    const page = await browser.newPage({ viewport: { width: 1366, height: 768 } });
    const errors = [];
    page.on("pageerror", e => errors.push(e.message));
    await page.goto(url);
    const height = () => page.locator(".flow-canvas").evaluate(el => el.clientHeight);
    const initial = await height();
    assert.ok(initial > 300);
    await page.click("#operator-open");
    await page.selectOption("#operator-route", "editor/draft-lost");
    await page.fill("#operator-goal", directions.desired_behavior);
    await page.fill("#operator-criteria", directions.acceptance_criteria);
    await page.fill("#operator-note", privateNote);
    assert.equal(await page.locator("#operator-request-form").evaluate(el => el.checkValidity()), false);
    await page.check("#operator-share");
    await page.click("#operator-submit");
    await page.waitForSelector("#operator-receipts li");
    const [item] = (await (await fetch(api)).json()).items;
    const duplicate = { ...input, id: item.id.slice(3), ...directions, share_with_workers: true };
    assert.equal((await post(duplicate)).status, 202);
    assert.equal((await post({ ...duplicate, acceptance_criteria: "different" })).status, 422);
    assert.equal(item.note, privateNote);
    assert.equal((await tick()).delivery.state, "merged");
    assert.deepEqual(calls.map(call => call.model), ["propose", "review"]);
    for (const call of calls) {
      assert.ok(!JSON.stringify(call).includes(privateNote));
      assert.ok(!call.messages[0].content.includes(directions.desired_behavior));
      assert.deepEqual(JSON.parse(call.messages[1].content).directions, [directions]);
    }
    const status = await (await fetch(url + "/api/status")).text();
    assert.ok(!status.includes(privateNote) && !status.includes(directions.desired_behavior));
    await page.click("#operator-close");
    await page.click("#operator-open");
    await page.getByText("統合済み（本番未反映）", { exact: true }).waitFor();
    await page.getByText(/変更リスク.*ローカル基準/).waitFor();
    await page.click("#operator-receipts summary");
    assert.ok((await page.innerText("#operator-receipts")).includes(privateNote));
    for (let i = 0; i < 20; i++) {
      const updates = i < 5 ? { ...directions, share_with_workers: true } : {};
      assert.equal((await post({ ...input, id: i.toString().padStart(32, "0"), ...updates })).status, 202);
    }
    assert.equal((await post({ ...input, ...directions, share_with_workers: true })).status, 422);
    await page.reload();
    await page.click("#operator-open");
    await page.waitForSelector("#operator-receipts li:nth-child(20)");
    assert.ok(await page.locator("#operator-receipts").evaluate(el => el.scrollHeight > el.clientHeight));
    await page.click("#operator-close");
    assert.equal(await height(), initial);
    await page.setViewportSize({ width: 390, height: 844 });
    await page.click("#operator-open");
    assert.ok(await page.locator("#operator-panel").evaluate(el => el.scrollWidth <= el.clientWidth));
    assert.deepEqual(errors, []);
  } finally {
    if (browser) await browser.close();
    ui?.kill();
    mock.close();
    rmSync(dir, { recursive: true, force: true });
  }
});
