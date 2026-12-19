import { chromium } from "playwright";
import { parseArgs } from "node:util";
import { readFile } from "node:fs/promises";
import { randomUUID } from "node:crypto";
import { execFileSync } from "node:child_process";
import { resolve } from "node:path";

const FIXTURE = "http://editor.factory-fixture.invalid/";
const DRAFT = "Factory QA example draft";
const MAX_STEPS = 5;
const SCENARIO = "save-and-reopen";
const ACTIONS = ["show-help", "enter-draft", "save", "reopen"];
const SYSTEM = "You are the tester of a synthetic editor. Write a sample draft, save it, then reopen the editor. "
  + "Optional: show help once. Choose only an allowed action based on observed UI state. "
  + 'Return a single JSON object exactly like {"action":"enter-draft"}, no prose.';

function invalid(message) { throw new Error(message); }

async function responseText(response) {
  const reader = response.body?.getReader();
  if (!reader) invalid("planner response missing");
  try {
    let size = 0;
    const chunks = [];
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > 16384) invalid("planner response too large");
      chunks.push(value);
    }
    return Buffer.concat(chunks).toString("utf8");
  } finally { await reader.cancel().catch(() => {}); }
}

function planner(values) {
  if (!values.endpoint || !values.model || !/^[A-Za-z0-9._:/-]{1,128}$/.test(values.model)) {
    invalid("model mode needs --endpoint and --model");
  }
  const url = new URL(values.endpoint);
  if (!["127.0.0.1", "[::1]"].includes(url.hostname)
      || !["http:", "https:"].includes(url.protocol)
      || url.username || url.password || url.search || url.hash
      || !url.pathname.endsWith("/chat/completions")) {
    invalid("planner must be an explicit loopback chat/completions endpoint");
  }
  return async (state, allowed) => {
    const response = await fetch(url, {
      method: "POST", redirect: "error", signal: AbortSignal.timeout(4500),
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        model: values.model, stream: false, max_tokens: 64,
        messages: [{ role: "system", content: SYSTEM },
          { role: "user", content: JSON.stringify({ state, allowed }) }],
      }),
    });
    if (!response.ok) invalid("planner HTTP error");
    const envelope = JSON.parse(await responseText(response));
    if (!Array.isArray(envelope.choices) || envelope.choices.length !== 1) invalid("bad planner envelope");
    const choice = envelope.choices[0];
    const content = choice?.message?.content;
    if (choice?.finish_reason !== "stop" || typeof content !== "string"
        || choice.message.tool_calls || choice.message.function_call || choice.message.refusal
        || content.length > 128) invalid("bad planner message");
    // Closed grammar rejects unknown fields, duplicate keys, and any extra instruction.
    const parsed = content.match(/^\s*\{\s*"action"\s*:\s*"([a-z-]+)"\s*\}\s*$/);
    if (!parsed || !allowed.includes(parsed[1])) invalid("planner chose invalid action");
    return parsed[1];
  };
}

function report(values, id) {
  if (!values.db) return null;
  const output = execFileSync(resolve(values.binary ?? "target/debug/factory"),
    ["--db", resolve(values.db), "observe-agent-tester"], {
      input: JSON.stringify({ id, scenario: SCENARIO, outcome: "draft-lost" }),
      encoding: "utf8", timeout: 5000, maxBuffer: 65536, stdio: ["pipe", "pipe", "pipe"],
    });
  const receipt = JSON.parse(output);
  if (!receipt.accepted || !/^[a-f0-9]{64}$/.test(receipt.issue_id)) invalid("missing Factory receipt");
  return receipt.issue_id;
}

async function run(values) {
  if (!["script", "model"].includes(values.mode)) invalid("choose --mode script or model");
  if (!["healthy", "lost-draft"].includes(values.fixture)) invalid("choose --fixture healthy or lost-draft");
  if (values.mode === "script" && (values.endpoint || values.model)) invalid("script mode does not call a planner");
  const choose = values.mode === "model" ? planner(values)
    : async (_state, allowed) => allowed.find(action => action !== "show-help");
  const html = (await readFile(new URL("editor.html", import.meta.url), "utf8"))
    .replace("__FACTORY_FIXTURE_LOSE_DRAFT__", JSON.stringify(values.fixture === "lost-draft"));
  const id = randomUUID();
  const browser = await chromium.launch({ headless: true, timeout: 12000,
    args: ["--disable-background-networking", "--no-proxy-server"],
    ...(values.chrome ? { executablePath: resolve(values.chrome) } : {}) });
  try {
    const context = await browser.newContext({ serviceWorkers: "block" });
    // There is no live target or profile. Only this in-memory fixture is reachable.
    await context.route("**/*", route => route.request().url() === FIXTURE
      && route.request().method() === "GET"
      ? route.fulfill({ status: 200, contentType: "text/html; charset=utf-8",
        headers: { "content-security-policy": "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'none'; form-action 'none'" },
        body: html })
      : route.abort());
    const page = await context.newPage();
    page.setDefaultTimeout(1500);
    await page.goto(FIXTURE, { timeout: 3500 });
    const draft = page.getByRole("textbox", { name: "Draft" });
    const status = page.getByRole("status");
    const help = page.getByRole("button", { name: "Show help" });
    const save = page.getByRole("button", { name: "Save draft" });
    const trace = [];
    for (let step = 0; step < MAX_STEPS; step++) {
      const state = {
        draft_entered: await draft.inputValue() === DRAFT,
        save_confirmed: (await status.textContent()) === "Saved",
        help_open: (await help.getAttribute("aria-expanded")) === "true",
      };
      const available = state.save_confirmed ? "reopen" : state.draft_entered ? "save" : "enter-draft";
      const allowed = ACTIONS.filter(action => action === available
        || (action === "show-help" && !trace.includes("show-help")));
      const action = await choose(state, allowed);
      trace.push(action);
      switch (action) {
        case "show-help": await help.click(); break;
        case "enter-draft": await draft.fill(DRAFT); break;
        case "save": await save.click(); break;
        case "reopen": {
          if (!trace.includes("save") || !state.draft_entered || !state.save_confirmed) {
            invalid("UI did not confirm a saved draft");
          }
          await page.reload({ timeout: 3500 });
          // Model verdicts never count as evidence; assert actual reopened UI.
          const passed = await draft.inputValue() === DRAFT;
          const issue = passed ? null : report(values, id);
          return { run_id: id, origin: "agent-tester", mode: values.mode, fixture: values.fixture,
            scenario: SCENARIO, result: passed ? "passed" : "finding",
            observed: passed ? "draft-restored" : "draft-lost", actions: trace, issue_id: issue };
        }
        default: invalid("unexpected action");
      }
    }
    invalid("planner did not complete the bounded scenario");
  } finally {
    await browser.close();
  }
}

try {
  const { values } = parseArgs({ options: {
    mode: { type: "string", default: "script" },
    fixture: { type: "string", default: "healthy" },
    endpoint: { type: "string" }, model: { type: "string" },
    binary: { type: "string" }, db: { type: "string" }, chrome: { type: "string" },
  } });
  // Protect the operator if a launcher/browser stalls beyond internal action bounds.
  const deadline = setTimeout(() => { console.error("Agent tester exceeded its run budget"); process.exit(1); }, 55000);
  try { console.log(JSON.stringify(await run(values))); } finally { clearTimeout(deadline); }
} catch (error) {
  console.error("Agent tester aborted: " + (error?.message?.split("\n", 1)[0] ?? "unknown failure"));
  process.exitCode = 1;
}
