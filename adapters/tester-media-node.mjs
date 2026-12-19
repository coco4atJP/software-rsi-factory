// First-party tester media spool. One product-server process owns the private directory.
import { mkdir, readdir, readFile, rename, rm, stat, writeFile } from "node:fs/promises";
import { isAbsolute, join } from "node:path";
import { createHash } from "node:crypto";

const UUID = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/;
const ISSUE = /^[a-f0-9]{64}$/;
const TOKEN = /^[a-z0-9][a-z0-9_-]{0,63}$/;
const MAX_CLIP = 6 * 1024 * 1024;
const FILE_LIMIT = 64;
const MIME = ["video/webm", "video/mp4"];
function kind(bytes) {
  if (bytes.length >= 12 && bytes.subarray(4, 8).toString("ascii") === "ftyp") return "video/mp4";
  if (bytes.length >= 4 && bytes.subarray(0, 4).equals(Buffer.from([0x1a, 0x45, 0xdf, 0xa3]))) return "video/webm";
  return null;
}

async function readBounded(request) {
  if (!request.body) return null;
  const reader = request.body.getReader();
  const parts = [];
  let size = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > MAX_CLIP) {
        void reader.cancel().catch(() => {});
        return null;
      }
      parts.push(value);
    }
    return size === 0 ? null : Buffer.concat(parts, size);
  } finally {
    reader.releaseLock();
  }
}

export function createTesterMediaInbox({
  directory,
  ttlMs = 60 * 60 * 1000,
  sweepMs = 60_000,
  now = Date.now,
} = {}) {
  if (!isAbsolute(directory ?? "") || !Number.isInteger(ttlMs) || ttlMs < 60_000 ||
      ttlMs > 24 * 60 * 60_000 || !Number.isInteger(sweepMs) || sweepMs < 1000 || sweepMs > 60_000) {
    throw new TypeError("configure a private absolute spool directory and a deadline of 1 min–24 h");
  }
  let tail = Promise.resolve();
  const exclusive = (fn) => {
    const result = tail.then(fn);
    tail = result.catch(() => {});
    return result;
  };
  const remove = id => rm(join(directory, id), { recursive: true, force: true });
  const backoff = new Map();
  const active = new Map(); // id -> cancellation signal while a worker uses a clip
  let working = false, inflight = 0;
  const entries = async () => {
    await mkdir(directory, { recursive: true, mode: 0o700 });
    const st = await stat(directory);
    if (!st.isDirectory() || (st.mode & 0o077)) throw new Error("tester spool is not private");
    return (await readdir(directory, { withFileTypes: true }))
      .filter(e => UUID.test(e.name) && e.isDirectory()).map(e => e.name);
  };
  async function meta(id) {
    try {
      const raw = await readFile(join(directory, id, "ready.json"), "utf8");
      return JSON.parse(raw);
    } catch (error) {
      if (error?.code === "ENOENT" || error instanceof SyntaxError) return null;
      throw error;
    }
  }
  async function sweep() {
    const live = [];
    for (const id of await entries()) {
      const m = await meta(id);
      const t = now();
      if (!m || !Number.isFinite(m.expiresAt) || !Number.isFinite(m.receivedAt) ||
          t < m.receivedAt || t >= m.expiresAt) {
        active.get(id)?.abort();
        backoff.delete(id);
        await remove(id);
      } else {
        live.push({ ...m, id });
      }
    }
    return live.sort((a, b) => a.receivedAt - b.receivedAt);
  }
  // App registers this at startup, including before the first upload after reboot.
  const timer = setInterval(() => { void exclusive(sweep).catch(() => {}); }, sweepMs);
  timer.unref?.();
  void exclusive(sweep).catch(() => {});

  async function enqueue({ id, bytes, mime }) {
    return exclusive(async () => {
      const list = await sweep();
      const digest = createHash("sha256").update(bytes).digest("hex");
      const previous = list.find(x => x.id === id);
      if (previous) return previous.mime === mime && previous.digest === digest ? 202 : 409;
      if (list.length >= FILE_LIMIT) return 429;
      const parent = join(directory, id);
      const t = now();
      await mkdir(parent, { mode: 0o700 });
      try {
        await writeFile(join(parent, "clip.media"), bytes, { mode: 0o600, flag: "wx" });
        await writeFile(join(parent, "meta.tmp"), JSON.stringify({
          mime, digest, receivedAt: t, expiresAt: t + ttlMs,
        }), { mode: 0o600, flag: "wx" });
        await rename(join(parent, "meta.tmp"), join(parent, "ready.json"));
      } catch (err) {
        // A partial clip is never offered to the processor.
        await remove(id);
        throw err;
      }
      return 202;
    });
  }

  function makeRoute({ origin, authorize }) {
    const url = new URL(origin);
    if (typeof authorize !== "function" || !(url.protocol === "https:" ||
        (url.protocol === "http:" && ["127.0.0.1", "localhost", "[::1]"].includes(url.hostname)))) {
      throw new TypeError("require a first-party HTTPS route and tester authorization");
    }
    const response = status => Response.json({ accepted: status === 202 }, {
      status, headers: { "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff" },
    });
    return async request => {
      if (request.method !== "POST") return response(405);
      if (request.headers.get("origin") !== url.origin) return response(403);
      const id = request.headers.get("x-factory-clip");
      const mime = request.headers.get("content-type")?.split(";")[0].trim().toLowerCase();
      if (!UUID.test(id ?? "") || !MIME.includes(mime)) return response(422);
      try {
        // Resolve from the product's authenticated tester session, current recording consent,
        // and the per-tester rate limit; never from a consent field submitted with this body.
        if (await authorize(request) !== true) return response(403);
        if (inflight >= 4) return response(429);
        inflight++;
        try {
          const bytes = await readBounded(request);
          if (!bytes) return response(413);
          if (kind(bytes) !== mime) return response(422);
          return response(await enqueue({ id, bytes, mime }));
        } finally {
          inflight--;
        }
      } catch {
        return response(503);
      }
    };
  }

  // analysis returns a fixed { port, reason } finding, or null for human review.
  // Enqueue/cleanup never pass recordings to an external service.
  async function processNext({ analyze, createIssue }) {
    if (working) return { state: "busy" };
    working = true;
    let selected;
    const abort = new AbortController();
    let deadlineTimer;
    let bytes;
    try {
      selected = await exclusive(async () => (await sweep()).find(x => (backoff.get(x.id) ?? 0) <= now()));
      if (!selected) return { state: "empty" };
      const { id, mime, expiresAt } = selected;
      active.set(id, abort);
      const available = () => !abort.signal.aborted && now() < expiresAt;
      if (!available()) return { state: "expired" };
      deadlineTimer = setTimeout(() => abort.abort(), Math.max(0, expiresAt - now()));
      bytes = await readFile(join(directory, id, "clip.media"));
      abort.signal.addEventListener("abort", () => bytes?.fill(0), { once: true });
      if (!available()) return { state: "expired" };
      if (bytes.length > MAX_CLIP || kind(bytes) !== mime ||
          createHash("sha256").update(bytes).digest("hex") !== selected.digest) {
        await exclusive(() => remove(id));
        return { state: "invalid" };
      }
      const finding = await analyze({ id, mime, bytes, signal: abort.signal, expiresAt });
      if (!available()) return { state: "expired" };
      if (finding === null) return { state: "needs-review" };
      if (!TOKEN.test(finding?.port ?? "") || !TOKEN.test(finding?.reason ?? "")) {
        return { state: "needs-review" };
      }
      const result = await createIssue({ id, port: finding.port, reason: finding.reason, signal: abort.signal });
      if (result?.accepted !== true || !ISSUE.test(result.issue_id ?? "")) {
        return { state: "retry" };
      }
      await exclusive(() => remove(id));
      backoff.delete(id);
      return { state: "complete", issueId: result.issue_id };
    } catch {
      return { state: "retry" }; // Keep only until the absolute retention limit.
    } finally {
      bytes?.fill(0);
      clearTimeout(deadlineTimer);
      if (selected) {
        active.delete(selected.id);
        // A clip waiting for manual review or a retry does not starve later arrivals.
        if (await meta(selected.id).catch(() => null)) backoff.set(selected.id, now() + 60_000);
      }
      working = false;
    }
  }
  function startProcessor({ analyze, createIssue, pollMs = 2500 }) {
    if (typeof analyze !== "function" || typeof createIssue !== "function" ||
        !Number.isInteger(pollMs) || pollMs < 1000 || pollMs > 60_000) {
      throw new TypeError("configure the server analyzer and Issue sink");
    }
    const tick = () => { void processNext({ analyze, createIssue }); };
    const worker = setInterval(tick, pollMs);
    worker.unref?.();
    tick();
    return () => clearInterval(worker);
  }
  return { makeRoute, processNext, startProcessor, sweepExpired: () => exclusive(sweep).then(() => undefined),
    close() { clearInterval(timer); for (const c of active.values()) c.abort(); } };
}
