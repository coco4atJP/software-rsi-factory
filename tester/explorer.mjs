// Real browser tester for an operator-exported static web product.
// The page supplies possible actions. Only the external oracle supplies verdicts.
import { chromium } from "playwright";
import { createHash } from "node:crypto";
import { lstat, readdir, readFile } from "node:fs/promises";
import { isIPv4 } from "node:net";
import { isAbsolute, join } from "node:path";
import { parseArgs } from "node:util";

const ORIGIN = "https://product.factory.invalid/";
const SAMPLE = "Factory QA";
const RELOAD = { kind: "reload", target: digest("reload") };
const TYPES = new Map(Object.entries({
  html: "text/html", css: "text/css", js: "text/javascript", mjs: "text/javascript",
  png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg", gif: "image/gif",
  svg: "image/svg+xml", webp: "image/webp", ico: "image/x-icon", avif: "image/avif",
  json: "application/json", webmanifest: "application/manifest+json",
  woff: "font/woff", woff2: "font/woff2", ttf: "font/ttf", wasm: "application/wasm",
}));
const HEADERS = {
  "Content-Security-Policy": "default-src 'none'; script-src 'self' 'unsafe-inline'; "
    + "style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self' data:; "
    + "base-uri 'none'; form-action 'self'; connect-src 'self'; frame-ancestors 'none'",
  "X-Content-Type-Options": "nosniff",
  "X-DNS-Prefetch-Control": "off",
  "Referrer-Policy": "no-referrer",
  "Cache-Control": "no-store",
};
const CONTROLS = "button,input,select,textarea,a[href],[role=button],[contenteditable=true]";

class Refusal extends Error {}
function requireThat(test, reason) {
  if (!test) throw new Refusal(reason);
}
function digest(value) {
  return createHash("sha256").update(JSON.stringify(value)).digest("hex");
}
function exactKeys(obj, allowed) {
  return obj && typeof obj === "object" && !Array.isArray(obj)
    && Object.keys(obj).every(key => allowed.includes(key));
}
function boundedText(value, limit) {
  return typeof value === "string" && value.trim() && value.length <= limit && !value.includes("\0");
}
async function jsonFile(path, reason) {
  requireThat(path && isAbsolute(path), reason);
  const info = await lstat(path);
  requireThat(info.isFile() && info.size <= 16384, reason);
  try { return JSON.parse(await readFile(path, "utf8")); }
  catch { throw new Refusal(reason); }
}
function config(input) {
  requireThat(exactKeys(input, ["entry", "maxSteps", "settleMs", "reload", "chrome", "invariant", "usability", "dexter"]), "invalid-config");
  const { usability, dexter, entry = "index.html", maxSteps = 12, settleMs = 75, reload = false, invariant, chrome } = input;
  requireThat(boundedText(entry, 256) && entry.endsWith(".html")
    && entry.split("/").every(part => /^[a-zA-Z0-9_-][a-zA-Z0-9_.-]*$/.test(part))
    && Number.isInteger(maxSteps) && maxSteps >= 1 && maxSteps <= 24
    && Number.isInteger(settleMs) && settleMs >= 0 && settleMs <= 350
    && (chrome === undefined || boundedText(chrome, 4096) && isAbsolute(chrome))
    && typeof reload === "boolean" && (!reload || invariant && maxSteps >= 2), "invalid-config");
  if (invariant !== undefined) {
    requireThat(exactKeys(invariant, ["after", "selector", "text", "value"])
      && boundedText(invariant.after, 256) && boundedText(invariant.selector, 256)
      && !(Object.hasOwn(invariant, "text") && Object.hasOwn(invariant, "value"))
      && ["text", "value"].every(key => !Object.hasOwn(invariant, key)
        || typeof invariant[key] === "string" && invariant[key].length <= 512), "invalid-config");
  }
  if (dexter !== undefined) {
    const parts = typeof dexter === "string" && /^ws:\/\/(127\.[0-9.]+|\[::1\]):([1-9]\d{0,4})\/ws$/.exec(dexter);
    requireThat(parts && (parts[1] === "[::1]" || isIPv4(parts[1])) && Number(parts[2]) <= 65535, "invalid-config");
  }
  if (usability !== undefined) {
    requireThat(invariant && exactKeys(usability, ["minTarget", "requireLabel", "maxActions"])
      && Object.keys(usability).length === 1
      && (Number.isInteger(usability.minTarget) && usability.minTarget >= 1 && usability.minTarget <= 256
        || usability.requireLabel === true
        || Number.isInteger(usability.maxActions) && usability.maxActions >= 1 && usability.maxActions <= maxSteps), "invalid-config");
  }
  const policy = digest([1, dexter, usability, entry, maxSteps, settleMs, reload, invariant?.after, invariant?.selector,
    invariant?.text, invariant?.value, SAMPLE]);
  return { entry, maxSteps, settleMs, reload, invariant, chrome, policy, dexter, usability };
}

// Capture the private export before launching Chromium. Never open a path
// supplied by a running page, follow a link, or serve dotfiles from a repository.
async function snapshot(root) {
  requireThat(root && isAbsolute(root) && (await lstat(root)).isDirectory(), "invalid-root");
  const files = new Map();
  let total = 0;
  let entries = 0;
  async function visit(dir, depth) {
    requireThat(depth <= 16, "snapshot-limit");
    for (const item of await readdir(join(root, dir), { withFileTypes: true })) {
      requireThat(++entries <= 4096, "snapshot-limit");
      if (item.name.startsWith(".") || item.name === "node_modules" || item.name.includes("\\")) continue;
      const name = dir + item.name;
      if (item.isDirectory()) {
        await visit(name + "/", depth + 1);
      } else if (item.isFile()) {
        const contentType = TYPES.get(name.split(".").pop().toLowerCase());
        if (!contentType) continue;
        const path = join(root, name);
        const info = await lstat(path);
        requireThat(info.isFile() && info.nlink === 1 && info.size <= 8 * 1024 * 1024, "invalid-asset");
        total += info.size;
        requireThat(total <= 32 * 1024 * 1024, "snapshot-limit");
        files.set(name, { body: await readFile(path), contentType, headers: HEADERS });
      }
    }
  }
  await visit("", 0);
  return files;
}

function validateReplay(record, cfg) {
  requireThat(exactKeys(record, ["state", "reason", "policy", "actions", "coverage", "proof", "improvement", "observed", "limit"])
    && ["finding", "passed", "improvement"].includes(record.state) && record.policy === cfg.policy
    && /^[a-f0-9]{64}$/.test(record.proof)
    && Array.isArray(record.actions) && record.actions.length > 0 && record.actions.length <= cfg.maxSteps
    && record.actions.every(a => exactKeys(a, ["kind", "target"])
      && ["fill", "click", "select", "check", "reload"].includes(a.kind)
      && typeof a.target === "string" && /^[a-f0-9]{64}$/.test(a.target)), "invalid-replay");
  return record.actions;
}

async function session(browser, files, cfg) {
  const context = await browser.newContext({
    offline: true, serviceWorkers: "block", acceptDownloads: false, permissions: [],
    viewport: { width: 1280, height: 800 }, locale: "en-US", reducedMotion: "reduce",
  });
  const live = { context, page: await context.newPage(), issue: "", fault: "" };
  const { page } = live;
  page.setDefaultTimeout(3000);
  page.setDefaultNavigationTimeout(6000);
  page.on("pageerror", error => {
    live.fault ||= digest([error.name, error.message.slice(0, 2048)]);
  });
  page.on("dialog", dialog => {
    live.issue = "unsafe-page";
    dialog.dismiss().catch(() => {});
  });
  page.on("download", download => {
    live.issue = "unsafe-page";
    download.cancel().catch(() => {});
  });
  context.on("page", popup => {
    live.issue = "unsafe-page";
    popup.close().catch(() => {});
  });
  await context.routeWebSocket(/.*/, ws => {
    live.issue = "blocked-request";
    ws.close().catch(() => {});
  });
  await context.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    let path;
    try { path = decodeURIComponent(url.pathname.slice(1)); } catch {}
    if (url.origin === new URL(ORIGIN).origin && !url.username && !url.password
        && request.method() === "GET" && path !== undefined) {
      const asset = files.get(path.endsWith("/") || path === "" ? path + "index.html" : path);
      if (asset) return route.fulfill(asset);
      if (path === "favicon.ico") return route.fulfill({ status: 204 });
    }
    live.issue = "blocked-request";
    await route.abort("blockedbyclient");
  });
  // A rejected network request or an unsupported browser capability is
  // an invalid experiment, not a product defect.
  await page.addInitScript(() => {
    window.addEventListener("securitypolicyviolation", () => { window.__factoryBlocked = true; });
  });
  try {
    await page.goto(new URL(cfg.entry, ORIGIN).href, { waitUntil: "domcontentloaded" });
    if (cfg.invariant) {
      const valid = await page.evaluate(({ after, selector }) => {
        try { document.querySelector(after); document.querySelector(selector); return true; }
        catch { return false; }
      }, cfg.invariant);
      requireThat(valid, "invalid-config");
    }
    return live;
  } catch (e) {
    await context.close();
    if (e instanceof Refusal) throw e;
    throw new Refusal(live.issue || (e?.name === "TimeoutError" ? "navigation-timeout" : "navigation-failed"));
  }
}

// Read only structural features required to select the next real input.
// Labels, page text, request URLs and typed values never enter a receipt.
async function observe(live, cfg) {
  const { page } = live;
  await page.waitForTimeout(cfg.settleMs);
  requireThat(!live.issue, live.issue);
  requireThat(page.url().startsWith(ORIGIN) && !await page.evaluate(() => window.__factoryBlocked),
    "blocked-request");
  const raw = await page.locator(CONTROLS).evaluateAll((elements, after) => {
    if (elements.length > 256) return null;
    const triggers = after ? document.querySelectorAll(after) : [];
    if (triggers.length > 1) return null;
    const seen = new Map();
    return elements.flatMap((el, index) => {
      if (el.matches(":disabled,[disabled],[readonly],[aria-disabled=true]") ||
          el.closest("[hidden],[inert],[aria-hidden=true]") || el.getClientRects().length === 0
          || getComputedStyle(el).visibility !== "visible"
          || el.checkVisibility?.({ checkOpacity: true }) === false) return [];
      const tag = el.localName;
      const type = el.type || "";
      // An accessibility fix may add a name. Keep replay identity stable.
      const anchor = el.id || el.getAttribute("data-testid") || el.name || "";
      const key = JSON.stringify([tag, type, String(anchor).slice(0, 256)]);
      const nth = seen.get(key) || 0;
      seen.set(key, nth + 1);
      const item = { key, nth, index, trigger: triggers[0] === el, kind: "click" };
      const candidate = [anchor, el.getAttribute("autocomplete"), el.getAttribute("aria-label"),
        el.name, el.getAttribute("title"), el.innerText?.slice(0, 512)].join(" ");
      if (/(?:password|passwd|secret|token|credential|credit.card|billing|checkout|payment|purchase|delete|destroy|logout|sign.out|erase|削除|課金|支払|購入|送金|退会)/i.test(candidate)) return [];
      if (tag === "a" && (el.origin !== location.origin || el.hasAttribute("download")
        || el.hasAttribute("target") && el.target !== "_self")) return [];
      if (tag === "select") {
        const option = Array.from(el.options).findIndex(o => !o.disabled && !o.selected && o.value !== "");
        if (option < 0) return [];
        Object.assign(item, { kind: "select", option });
      } else if (tag === "input" && ["checkbox", "radio"].includes(type)) {
        if (el.checked) return [];
        item.kind = "check";
      } else if (tag === "textarea" || el.isContentEditable
        || tag === "input" && ["text", "search", "email", "number", "url"].includes(type)) {
        if (el.isContentEditable ? el.textContent : el.value) return [];
        Object.assign(item, { kind: "fill", type });
      } else if (tag === "input" && !["submit", "button"].includes(type)) return [];
      item.state = ["aria-expanded", "aria-pressed", "aria-selected", "data-state"]
        .map(k => el.getAttribute(k)?.slice(0, 80));
      return [item];
    });
  }, cfg.invariant?.after);
  requireThat(Array.isArray(raw), "scope-changed");
  const choices = raw.map(item => ({
    ...item, action: { kind: item.kind, target: digest([item.key, item.nth, item.option]) },
  }));
  const state = digest([page.url(), choices.map(c => [c.action, c.trigger, c.state])]);
  return { state, choices };
}

async function satisfies(page, invariant) {
  const target = page.locator("css=" + invariant.selector);
  const count = await target.count();
  requireThat(count <= 1, "scope-changed");
  if (count !== 1 || !await target.isVisible()
      || await target.evaluate(el => el.checkVisibility?.({ checkOpacity: true }) === false)) return false;
  if (Object.hasOwn(invariant, "value")) return await target.inputValue() === invariant.value;
  if (Object.hasOwn(invariant, "text")) return (await target.innerText()).trim() === invariant.text;
  return true;
}

// Measure the actual triggering control before it disappears or navigates.
// Never count a smaller/shorter interaction as a gain if the task stops working.
async function measure(live, choice, goal, steps) {
  const el = live.page.locator(CONTROLS).nth(choice.index);
  if (goal.minTarget) {
    const box = await el.boundingBox();
    requireThat(box, "missing-target");
    return { reason: "small-target", limit: goal.minTarget,
      observed: Math.min(65535, Math.floor(Math.min(box.width, box.height))) };
  }
  if (goal.requireLabel) {
    const ax = await el.ariaSnapshot();
    const named = /^\s*-\s+[\w-]+\s+"[^"]+/.test(ax);
    return { reason: "missing-label", limit: 1, observed: Number(named) };
  }
  return { reason: "extra-steps", limit: goal.maxActions, observed: steps };
}

async function act(live, choice, cfg) {
  const el = live.page.locator(CONTROLS).nth(choice.index);
  const values = { email: "factory@example.invalid", number: "2", url: ORIGIN };
  try {
    switch (choice.kind) {
      case "fill": await el.fill(values[choice.type] || SAMPLE); break;
      case "click":
        if (cfg.dexter) {
          const { dexterClick } = await import("./dexter.mjs");
          await dexterClick(live.page, el, cfg.dexter);
        } else {
          await el.click();
        }
        break;
      case "check": await el.check(); break;
      case "select": await el.selectOption({ index: choice.option }); break;
      default: throw new Refusal("missing-target");
    }
  } catch {
    throw new Refusal(live.issue || (cfg.dexter && choice.kind === "click" ? "dexter-unavailable" : "missing-target"));
  }
}

function match(a, b) {
  return a && b && a.kind === b.kind && a.target === b.target;
}

// Bounded graph traversal. When a branch exhausts its reachable controls,
// rebuild another branch from a fresh profile and replay its prefix.
async function walk(browser, files, cfg, replay, interrupted = false) {
  const states = new Set();
  const taken = new Set();
  const visits = new Map();
  const frontier = [[]];
  let spent = 0;
  let last = [];
  function result(actions, reason, fault = "", metric) {
    let state = reason === "ok" ? "passed" : "finding";
    if (metric) {
      reason = metric.reason;
      if (reason === "extra-steps" ? metric.observed > metric.limit : metric.observed < metric.limit) {
        state = "improvement";
      }
    }
    return {
      state, reason, policy: cfg.policy,
      ...(metric && { improvement: true, observed: metric.observed, limit: metric.limit }),
      actions, coverage: { actions: spent, states: states.size },
      proof: digest([cfg.policy, actions, reason, fault, metric]),
    };
  }

  while (frontier.length && spent < cfg.maxSteps) {
    const prefix = replay ?? frontier.shift();
    const trace = [];
    const live = await session(browser, files, cfg);
    try {
      let pending = false;
      let metric;
      for (;;) {
        const { state, choices } = await observe(live, cfg);
        states.add(state);
        if (live.fault) {
          requireThat(trace.length, "no-coverage");
          return result(trace, "page-error", live.fault);
        }
        if (interrupted && trace.length === prefix.length) return result(trace, "ok");
        if (pending) {
          if (cfg.reload && trace.at(-1)?.kind !== "reload") {
            requireThat(spent < cfg.maxSteps, "no-coverage");
            requireThat(!replay || match(prefix[trace.length], RELOAD), "invalid-replay");
            await live.page.reload({ waitUntil: "domcontentloaded" });
            trace.push(RELOAD);
            spent++;
            continue;
          }
          if (replay) requireThat(trace.length === prefix.length, "scope-changed");
          if (!await satisfies(live.page, cfg.invariant)) return result(trace, "invariant");
          return result(trace, "ok", "", metric);
        }
        if (replay && trace.length === prefix.length) {
          requireThat(trace.length > 0 && !cfg.invariant, "no-coverage");
          return result(trace, "ok");
        }
        if (spent >= cfg.maxSteps) break;

        const key = choice => state + ":" + choice.action.target + ":" + choice.kind;
        const priority = choice => (visits.get(choice.action.target) || 0) * 10
          + (choice.kind !== "click" ? 0 : choice.trigger ? 1 : 2);
        let selected;
        if (trace.length < prefix.length) {
          selected = choices.find(c => match(c.action, prefix[trace.length]));
          requireThat(selected, "missing-target");
        } else {
          const available = choices.filter(c => !taken.has(key(c)))
            .sort((a, b) => priority(a) - priority(b));
          if (!available.length) break;
          selected = available[0];
          if (available.length > 1 && spent + trace.length + 2 <= cfg.maxSteps) {
            frontier.push([...trace]);
          }
        }
        taken.add(key(selected));
        visits.set(selected.action.target, (visits.get(selected.action.target) || 0) + 1);
        if (cfg.usability && selected.trigger) {
          metric = await measure(live, selected, cfg.usability, trace.length + 1);
        }
        await act(live, selected, cfg);
        trace.push(selected.action);
        spent++;
        pending = Boolean(cfg.invariant && selected.trigger);
      }
      if (trace.length) last = trace;
    } finally {
      await live.context.close();
    }
  }
  requireThat(spent > 0, "no-controls");
  requireThat(!cfg.invariant, "no-coverage");
  return result(last, "ok");
}

// Omit irrelevant clicks before flagging a long route. Never use an absent
// control, an untested new goal or a functional failure as a shorter path.
async function shorten(browser, files, cfg, record) {
  if (record.reason !== "extra-steps" || record.state !== "improvement") return record;
  let best = record;
  let replayBudget = 24;
  for (let i = 0; i < best.observed - 1 && best.state !== "passed";) {
    const path = best.actions.toSpliced(i, 1);
    if (replayBudget < path.length) break;
    replayBudget -= path.length;
    try {
      const attempt = await walk(browser, files, cfg, path);
      if (attempt.reason === "extra-steps") {
        best = attempt;
        continue;
      }
    } catch (e) {
      if (!(e instanceof Refusal && ["missing-target", "no-coverage"].includes(e.message))) throw e;
    }
    i++;
  }
  return best;
}

async function exercise(browser, files, cfg, record) {
  const path = record ? validateReplay(record, cfg) : null;
  if (record?.reason === "page-error" && cfg.invariant) {
    // A crash may have cut the original trace short, even before a required
    // reload. Reproduce every recorded action and separately finish the task.
    const prefix = await walk(browser, files, cfg, path, true);
    if (prefix.state !== "passed") return prefix;
    const complete = await exercise(browser, files, cfg, null);
    return complete.state === "passed" ? prefix : complete;
  }
  if (!cfg.usability?.maxActions) return walk(browser, files, cfg, path);
  if (!path) return shorten(browser, files, cfg, await walk(browser, files, cfg, null));

  // Only a measured path-length problem permits replacing a replay. First
  // exercise the original path when available, then independently rediscover
  // the same final control. Neither a regression nor a changed goal can pass.
  let exact;
  try {
    exact = await walk(browser, files, cfg, path);
  } catch (e) {
    if (!(e instanceof Refusal && e.message === "missing-target")) throw e;
  }
  if (record.state !== "improvement" || record.reason !== "extra-steps" || exact?.state === "finding") {
    requireThat(exact, "missing-target");
    return exact;
  }
  const fresh = await shorten(browser, files, cfg, await walk(browser, files, cfg, null));
  const trigger = cfg.reload ? -2 : -1;
  requireThat(fresh.reason === "extra-steps" && match(fresh.actions.at(trigger), path.at(trigger)), "scope-changed");
  if (fresh.observed < record.observed) return fresh;
  requireThat(exact, "missing-target");
  return exact;
}

async function run() {
  const { values } = parseArgs({ options: {
    validate: { type: "boolean" }, root: { type: "string" }, config: { type: "string" }, replay: { type: "string" },
  } });
  const cfg = config(await jsonFile(values.config, "invalid-config"));
  if (values.validate) return { state: "valid", policy: cfg.policy };
  if (cfg.dexter) {
    clearTimeout(deadline);
    deadline = setTimeout(() => fail("timeout"), 90000);
  }
  const files = await snapshot(values.root);
  requireThat(files.has(cfg.entry), "invalid-root");
  const replay = values.replay ? await jsonFile(values.replay, "invalid-replay") : null;
  requireThat(!values.replay || replay, "invalid-replay");
  const executablePath = cfg.chrome || process.env.FACTORY_TEST_CHROME;
  const browser = await chromium.launch({
    headless: true, executablePath, timeout: 8000,
    args: ["--disable-background-networking", "--disable-extensions",
      "--host-resolver-rules=MAP * ~NOTFOUND", "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
      "--proxy-server=http://127.0.0.1:1", "--proxy-bypass-list=<-loopback>"],
  }).catch(() => { throw new Refusal("browser-start-failed"); });
  try {
    activeBrowser = browser;
    const first = await exercise(browser, files, cfg, replay);
    if (first.state !== "passed") {
      const second = await walk(browser, files, cfg, first.actions);
      requireThat(second.proof === first.proof, "instability");
    }
    return first;
  } finally {
    await browser.close();
    activeBrowser = null;
  }
}

let activeBrowser;
let finished = false;
function fail(reason) {
  if (finished) return;
  finished = true;
  if (activeBrowser) {
    setTimeout(() => process.exit(2), 1200).unref();
    activeBrowser.close().catch(() => {});
  }
  process.stdout.write(JSON.stringify({ state: "unavailable", reason, actions: [],
    coverage: { actions: 0, states: 0 } }) + "\n", () => { process.exitCode = 2; });
}
let deadline = setTimeout(() => fail("timeout"), 20000);
try {
  const record = await run();
  if (!finished) {
    finished = true;
    console.log(JSON.stringify(record));
  }
} catch (e) {
  fail(e instanceof Refusal ? e.message : e?.name === "TimeoutError" ? "browser-timeout" : "unavailable");
} finally {
  clearTimeout(deadline);
}
