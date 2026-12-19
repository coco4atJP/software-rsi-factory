import assert from "node:assert/strict";
import { execFile, execFileSync } from "node:child_process";
import { createServer } from "node:http";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { promisify } from "node:util";
import { fileURLToPath } from "node:url";

const exec = promisify(execFile);
const root = mkdtempSync(join(tmpdir(), "factory-agent-tester-"));
const database = join(root, "tester.sqlite3");
const binary = resolve(process.argv[2] ?? "target/debug/factory");
const chrome = process.argv[3] ? ["--chrome", process.argv[3]] : [];
const script = fileURLToPath(new URL("agent-browser.mjs", import.meta.url));
const calls = [];
let responseAction = null;
const server = createServer(async (req, res) => {
  try {
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    const { messages, model } = JSON.parse(Buffer.concat(chunks).toString());
    assert.equal(req.url, "/v1/chat/completions");
    assert.equal(model, "synthetic-test");
    const request = JSON.parse(messages[1].content);
    assert.deepEqual(Object.keys(request).sort(), ["allowed", "state"]);
    assert.deepEqual(Object.keys(request.state).sort(), ["draft_entered", "help_open", "save_confirmed"]);
    assert(Object.values(request.state).every(x => typeof x === "boolean"));
    calls.push(request);
    const action = responseAction ?? request.allowed[0];
    res.setHeader("Content-Type", "application/json");
    res.end(JSON.stringify({
      choices: [{ finish_reason: "stop", message: { content: JSON.stringify({ action }) } }],
    }));
  } catch {
    res.writeHead(400).end();
  }
});
await new Promise(ok => server.listen(0, "127.0.0.1", ok));
const endpoint = ["--endpoint", "http://127.0.0.1:" + server.address().port + "/v1/chat/completions",
  "--model", "synthetic-test"];
async function run(...args) {
  const result = await exec(process.execPath, [script, ...chrome, "--binary", binary,
    "--db", database, ...args], { timeout: 60000 });
  return JSON.parse(result.stdout);
}
function cli(cmd, args = [], input) {
  return JSON.parse(execFileSync(binary, ["--db", database, cmd, ...args],
    { input, encoding: "utf8", timeout: 6000 }));
}
try {
  assert.equal((await run()).result, "passed");
  assert.equal(calls.length, 0);
  assert.deepEqual(cli("issues"), []);
  const defect = await run("--mode", "model", "--fixture", "lost-draft", ...endpoint);
  assert.equal(defect.result, "finding");
  assert.equal(defect.observed, "draft-lost");
  assert.deepEqual(defect.actions, ["show-help", "enter-draft", "save", "reopen"]);
  assert.equal(calls.length, 4);
  const [qa] = cli("issues");
  assert.equal(qa.id, defect.issue_id);
  assert.equal(qa.kind, "agent-tester");
  assert.equal(qa.state, "investigate");
  assert.deepEqual(qa.evidence_ids, ["agent-tester-" + defect.run_id]);
  const same = cli("observe-agent-tester", [],
    JSON.stringify({ id: defect.run_id, scenario: "save-and-reopen", outcome: "draft-lost" }));
  assert.equal(same.duplicate, true);
  assert.equal(same.issue_id, qa.id);
  const human = JSON.stringify({ id: defect.run_id, port: "save", reason: "draft-lost" });
  cli("feedback", ["--manifest", resolve("fixtures/feedback.toml")], human);
  cli("observe-agent-tester", [], JSON.stringify({ id: defect.run_id, scenario: "save-and-reopen", outcome: "draft-lost" }));
  assert.deepEqual(cli("issues").map(i => i.kind).sort(), ["agent-tester", "product"]);
  responseAction = "confirm-release";
  await assert.rejects(run("--mode", "model", "--fixture", "lost-draft", ...endpoint),
    error => /planner chose invalid action/.test(error.stderr));
  await assert.rejects(run("--mode", "model", "--endpoint", "https://example.com/v1/chat/completions",
    "--model", "synthetic-test"), error => /explicit loopback/.test(error.stderr));
  assert.equal(cli("issues").length, 2);
  console.log("Chromium script baseline and bounded model QA -> Factory candidate: passed");
} finally {
  await new Promise(ok => server.close(ok));
  rmSync(root, { recursive: true, force: true });
}
