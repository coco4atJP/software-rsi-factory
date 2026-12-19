import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { existsSync } from "node:fs";
import { mkdtemp, mkdir, rm, symlink, writeFile } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

const run = promisify(execFile);
const script = fileURLToPath(new URL("../tester/explorer.mjs", import.meta.url));
const chrome = process.env.FACTORY_TEST_CHROME || [
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  "/usr/bin/google-chrome", "/usr/bin/chromium",
].find(existsSync);
const options = {
  skip: existsSync(new URL("../tester/node_modules/playwright/index.mjs", import.meta.url))
    ? false : "install tester Playwright dependencies to run browser checks",
  timeout: 90_000,
};

async function app(t) {
  const dir = await mkdtemp(join(tmpdir(), "factory-ui-explore-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const root = join(dir, "product");
  await mkdir(root);
  const config = join(dir, "config.json");
  const record = join(dir, "proof.json");
  const asset = (name, content) => writeFile(join(root, name), content);
  async function exercise(input, replay, expected = 0, validate = false) {
    await writeFile(config, JSON.stringify({ chrome, settleMs: 35, ...input }));
    const args = [script, "--root", root, "--config", config];
    if (validate) args.push("--validate");
    if (replay) {
      await writeFile(record, JSON.stringify(replay));
      args.push("--replay", record);
    }
    const answer = await run(process.execPath, args, { timeout: 25000 }).catch(e => e);
    assert.equal(answer.code ?? 0, expected, JSON.stringify([answer.stdout, answer.stderr]));
    assert.equal(answer.stderr, "");
    assert.doesNotMatch(answer.stdout, /private-|Factory QA|#save|https?:\/\//);
    return JSON.parse(answer.stdout);
  }
  return { dir, root, asset, exercise };
}

test("exploration traverses observed controls, recovers a branch and replays against a new snapshot", options, async t => {
  const { asset, exercise } = await app(t);
  const cfg = { invariant: { after: "#save", selector: "#status", text: "Stored" } };
  await asset("index.html", '<button id="dead" onclick="document.body.replaceChildren()">Details</button>' +
    '<a href="compose.html">Compose</a>');
  await asset("compose.html", '<textarea id="draft"></textarea>' +
    '<select id="mode"><option value="">Choose</option><option>Keep</option></select>' +
    '<input id="ok" type="checkbox"><button id="save" disabled>Save</button>' +
    '<output id="status"></output><script src="app.js"></script>');
  const logic = 'const field = document.querySelector("#status");' +
    'document.onchange = () => { save.disabled = !draft.value || !mode.value || !ok.checked; };' +
    'save.onclick = () => { field.innerText = "private-defect"; };';
  await asset("app.js", logic);
  const finding = await exercise(cfg);
  assert.equal(finding.state, "finding");
  assert.equal(finding.reason, "invariant");
  assert.deepEqual(finding.actions.map(a => a.kind), ["click", "fill", "select", "check", "click"]);
  assert.ok(finding.coverage.actions > finding.actions.length);
  assert.ok(finding.coverage.states >= 4);
  assert.equal((await exercise(cfg, finding)).proof, finding.proof);
  await asset("app.js", logic.replace("private-defect", "Stored"));
  const fixed = await exercise(cfg, finding);
  assert.equal(fixed.state, "passed");
  assert.deepEqual(fixed.actions, finding.actions);
  await asset("app.js", logic.replace("private-defect", "Stored") + 'field.style.opacity = "0";');
  assert.equal((await exercise(cfg, finding)).state, "finding");
  assert.equal((await exercise({ ...cfg, maxSteps: 20 }, finding, 2)).reason, "invalid-replay");
  await asset("compose.html", "<main>Control vanished</main>");
  assert.equal((await exercise(cfg, finding, 2)).reason, "missing-target");
});

test("a functional persistence flow can have a measurable UI problem; a broken flow cannot win by resizing", options, async t => {
  const { asset, exercise } = await app(t);
  const cfg = { maxSteps: 6, reload: true, invariant: { after: "#save", selector: "#draft", value: "Factory QA" },
    usability: { minTarget: 44 } };
  const editor = size => '<textarea id="draft"></textarea><button id="save" style="width:' + size
    + 'px;height:' + size + 'px">Save</button><script>draft.value = localStorage.text || "";'
    + 'save.onclick = () => { localStorage.text = draft.value; };</script>';
  await asset("index.html", editor(20));
  const issue = await exercise(cfg);
  assert.equal(issue.state, "improvement");
  assert.equal(issue.reason, "small-target");
  assert.equal(issue.observed, 20);
  assert.equal(issue.limit, 44);
  assert.deepEqual(issue.actions.map(a => a.kind), ["fill", "click", "reload"]);
  await asset("index.html", editor(44).replace("= draft.value;", '= "";'));
  assert.equal((await exercise(cfg, issue)).state, "finding");
  await asset("index.html", editor(44));
  const fixed = await exercise(cfg, issue);
  assert.equal(fixed.state, "passed");
  assert.equal(fixed.observed, fixed.limit);
  assert.deepEqual(fixed.actions, issue.actions);
});

test("missing accessible names and unnecessarily long paths use explicit goals", options, async t => {
  const { asset, exercise } = await app(t);
  const cfg = { invariant: { after: "#go", selector: "#result", text: "Done" } };
  const html = '<button id="next" onclick="go.hidden=false">Open</button>'
    + '<button id="go" hidden onclick="result.innerText=\'Done\'"></button><p id="result"></p>';
  await asset("index.html", html);
  const labels = { ...cfg, usability: { requireLabel: true } };
  const missing = await exercise(labels);
  assert.deepEqual([missing.state, missing.reason, missing.observed], ["improvement", "missing-label", 0]);
  const steps = { ...cfg, usability: { maxActions: 1 } };
  const long = await exercise(steps);
  assert.deepEqual([long.state, long.reason, long.observed], ["improvement", "extra-steps", 2]);
  await asset("index.html", html.replace(" hidden", ' aria-label="Finish"'));
  const named = await exercise(labels, missing);
  assert.equal(named.state, "passed");
  assert.equal(named.observed, 1);
  const short = await exercise(steps, long);
  assert.equal(short.state, "passed");
  assert.equal(short.observed, 1);
  const direct = html.slice(html.indexOf('<button id="go"')).replace(" hidden", "");
  await asset("index.html", direct);
  assert.equal((await exercise(steps, long)).observed, 1);
  const noId = direct.replace(' id="go"', "");
  const anonymous = { ...labels, invariant: { ...cfg.invariant, after: "button" } };
  await asset("index.html", noId);
  const unnamed = await exercise(anonymous);
  assert.equal(unnamed.observed, 0);
  await asset("index.html", noId.replace("<button", '<button aria-label="Finish"'));
  assert.equal((await exercise(anonymous, unnamed)).observed, 1);
  await asset("index.html", '<button id="unrelated">Hint</button>' + html);
  assert.equal((await exercise(steps)).observed, 2);
});

test("deterministic uncaught errors reproduce, unstable errors and missing coverage are not findings", options, async t => {
  const { asset, exercise } = await app(t);
  await asset("index.html", '<button onclick="throw new Error(\'private-error\')">Open</button>');
  const result = await exercise({});
  assert.deepEqual([result.state, result.reason], ["finding", "page-error"]);
  await asset("index.html", '<button onclick="throw new Error(crypto.randomUUID())">Open</button>');
  assert.equal((await exercise({}, undefined, 2)).reason, "instability");
  await asset("index.html", '<button disabled>Open</button><input type="password"><button>Delete</button>'
    + '<div style="opacity:0"><button onclick="throw Error()">Invisible</button></div>');
  assert.equal((await exercise({}, undefined, 2)).reason, "no-controls");
  await asset("index.html", '<button>Open</button>');
  assert.equal((await exercise({ invariant: { after: "#save", selector: "#result" } }, undefined, 2)).reason, "no-coverage");
});

test("repairing a crash before reload still requires the full task to succeed", options, async t => {
  const { asset, exercise } = await app(t);
  const cfg = { reload: true, invariant: { after: "#save", selector: "#draft", value: "Factory QA" } };
  const form = handler => '<textarea id="draft"></textarea><button id="save">Save</button>'
    + '<script>draft.value = localStorage.text || ""; save.onclick = () => { ' + handler + ' };</script>';
  await asset("index.html", form('throw new Error("private-error")'));
  const crash = await exercise(cfg);
  assert.equal(crash.reason, "page-error");
  assert.deepEqual(crash.actions.map(a => a.kind), ["fill", "click"]);
  await asset("index.html", form(""));
  assert.equal((await exercise(cfg, crash)).reason, "invariant");
  await asset("index.html", form("localStorage.text = draft.value"));
  const fix = await exercise(cfg, crash);
  assert.equal(fix.state, "passed");
  assert.deepEqual(fix.actions, crash.actions);
});

test("the static export refuses network, hidden files, symlinks, untrusted endpoints and arbitrary instructions", options, async t => {
  const { dir, root, asset, exercise } = await app(t);
  let requests = 0;
  const server = createServer((_, response) => { requests++; response.end("private-network"); });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  t.after(() => server.close());
  await asset("index.html", '<script>fetch("http://127.0.0.1:' + server.address().port
    + '/").catch(() => {})</script><button>Open</button>');
  assert.equal((await exercise({}, undefined, 2)).reason, "blocked-request");
  assert.equal(requests, 0);
  const offline = await exercise({ chrome: join(dir, "private-missing-browser") }, undefined, 2);
  assert.equal(offline.state, "unavailable");
  assert.equal(offline.reason, "browser-start-failed");
  await writeFile(join(dir, "private.js"), 'throw new Error("private-page")');
  await symlink(join(dir, "private.js"), join(root, "alias.js"));
  await asset(".secret.js", 'throw new Error("private-page")');
  await asset("index.html", '<script src="alias.js"></script><script src=".secret.js"></script><button>Open</button>');
  assert.equal((await exercise({}, undefined, 2)).reason, "blocked-request");
  for (const invalid of [{ entry: "../private.html" }, { steps: ["click"] }, { maxSteps: 100 },
    { dexter: "ws://127.1:8765/ws" }, { dexter: "ws://127.0.0.1:8765/ws?x=1" },
    { dexter: "ws://127.0.0.1:65536/ws" }, { dexter: "ws://127.08.0.1:8765/ws" },
    { dexter: "ws://example.invalid:8765/ws" }, { usability: { minTarget: 44 } }]) {
    assert.equal((await exercise(invalid, undefined, 2, true)).reason, "invalid-config");
  }
  assert.equal((await exercise({ dexter: "ws://127.0.0.1:8765/ws" }, undefined, 0, true)).state, "valid");
  assert.equal((await exercise({ dexter: "ws://[::1]:8765/ws" }, undefined, 0, true)).state, "valid");
  await asset("index.html", '<button onclick="throw Error()">Open</button>');
  const dexter = "ws://127.0.0.1:" + server.address().port + "/ws";
  assert.equal((await exercise({ dexter }, undefined, 2)).reason, "dexter-unavailable");
  assert.equal(requests, 1);
});
