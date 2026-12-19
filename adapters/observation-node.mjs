// For a first-party Node backend. Never import into the browser build.
import { spawn } from "node:child_process";
import { isAbsolute } from "node:path";

const maxBytes = 1024;
const response = (accepted, status, duplicate) => Response.json(
  accepted ? { accepted, duplicate } : { accepted },
  { status, headers: { "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff" } },
);

async function boundedBody(request) {
  if (!request.body) return null;
  const reader = request.body.getReader();
  const output = new Uint8Array(maxBytes);
  let at = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      if (value.length > maxBytes - at) {
        void reader.cancel().catch(() => {});
        return null;
      }
      output.set(value, at);
      at += value.length;
    }
    return at === 0 ? null : output.slice(0, at);
  } finally {
    reader.releaseLock();
  }
}

export function createObservationRoute({ origin, authorize, accept }) {
  const expected = new URL(origin);
  const loopback = ["localhost", "127.0.0.1", "[::1]"].includes(expected.hostname);
  if ((expected.protocol !== "https:" && !(loopback && expected.protocol === "http:")) ||
      typeof authorize !== "function" || typeof accept !== "function") {
    throw new TypeError("configure HTTPS, product authorization and an observation sink");
  }
  return async function handle(request) {
    if (request.method !== "POST") return response(false, 405);
    if (request.headers.get("origin") !== expected.origin) return response(false, 403);
    if (request.headers.get("content-type")?.split(";")[0].trim().toLowerCase() !== "application/json") {
      return response(false, 415);
    }
    try {
      // Hook must invoke the product's own session, consent (for interaction) and rate-limit policies.
      // The payload here is still untrusted; only Rust assigns the event source and area.
      const bytes = await boundedBody(request);
      if (!bytes) return response(false, 413);
      let raw, input;
      try {
        raw = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
        input = JSON.parse(raw);
      } catch {
        return response(false, 422);
      }
      if (input === null || !["feedback", "interaction"].includes(input?.kind)) {
        return response(false, 422);
      }
      if (await authorize(request, input.kind) !== true) return response(false, 403);
      const result = await accept(raw);
      if (result?.accepted !== true || typeof result.duplicate !== "boolean") {
        return response(false, 503);
      }
      return response(true, 200, result.duplicate);
    } catch {
      return response(false, 503);
    }
  };
}

export function createLocalObservationSink(options) {
  return createCliSink(options, "observe");
}

// Called only inside trusted product server code; never mount this as a web handler.
export function createLocalRuntimeObserver(options) {
  const accept = createCliSink(options, "observe-runtime");
  return async function recordRuntime({ id, port, code }) {
    try {
      return (await accept(JSON.stringify({ id, port, code }))).accepted === true;
    } catch {
      return false; // Observation failure must not change the product outcome.
    }
  };
}

// Server-side only. The stable clip ID makes a retry safe after an interrupted delete.
export function createLocalTesterIssueSink(options) {
  const accept = createCliSink(options, "observe-tester");
  return ({ id, port, reason }) => accept(JSON.stringify({ id, port, reason }));
}

function createCliSink({ binary, database, manifest, maxInflight = 4 }, command) {
  if (![binary, database, manifest].every(p => typeof p === "string" && isAbsolute(p)) ||
      !Number.isInteger(maxInflight) || maxInflight < 1 || maxInflight > 16) {
    throw new TypeError("configure absolute Factory paths and a bounded worker count");
  }
  let inflight = 0;
  return async function accept(raw) {
    if (typeof raw !== "string" || Buffer.byteLength(raw) > maxBytes || inflight >= maxInflight) {
      throw new Error("observation not accepted");
    }
    inflight++;
    try {
      return await new Promise((resolve, reject) => {
        const child = spawn(binary, ["--db", database, command, "--manifest", manifest], {
          shell: false, env: {}, stdio: ["pipe", "pipe", "ignore"], timeout: 6500, killSignal: "SIGKILL",
        });
        let output = "";
        child.stdin.on("error", () => child.kill("SIGKILL"));
        child.on("error", reject);
        child.stdout.setEncoding("utf8");
        child.stdout.on("data", data => {
          output += data;
          if (output.length > maxBytes) child.kill("SIGKILL");
        });
        child.on("close", code => {
          if (code !== 0 || output.length > maxBytes) return reject(new Error("Factory rejected observation"));
          try { resolve(JSON.parse(output)); } catch (error) { reject(error); }
        });
        child.stdin.end(raw);
      });
    } finally {
      inflight--;
    }
  };
}
