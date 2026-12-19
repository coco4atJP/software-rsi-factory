import test from "node:test";
import assert from "node:assert/strict";
import { createObservation } from "../adapters/observation.mjs";
import { createObservationRoute } from "../adapters/observation-node.mjs";

const id = "12345678-1234-1234-1234-123456789abc";
const baseURL = "https://product.example/app?user=never-sent";
const ports = { save: { area: "editor", label: "保存", reasons: { "save-failed": "保存できない" } } };
const success = () => Response.json({ accepted: true, duplicate: false });

test("no interaction before opt-in, only fixed payload after it; cancel on revocation", async () => {
  let now = 1;
  const seen = [];
  const sdk = createObservation({
    ports, baseURL, now: () => now, newId: () => id,
    fetcher: async (url, options) => { seen.push({ url, options }); return success(); },
  });
  sdk.blocked("save");
  sdk.press("save");
  assert.equal(seen.length, 0);
  sdk.setInteractionConsent(true);
  sdk.blocked("other");
  for (const t of [50, 100, 150]) { now = t; sdk.press("save"); }
  assert.equal(seen.length, 1);
  const { url, options } = seen[0];
  assert.equal(url, "https://product.example/api/observation");
  assert.equal(options.redirect, "error");
  assert.equal(options.referrerPolicy, "no-referrer");
  assert.deepEqual(JSON.parse(options.body), { kind: "interaction", id, port: "save", code: "repeated-press" });
  sdk.setInteractionConsent(false);
  assert.equal(options.signal.aborted, true);
  sdk.blocked("save");
  assert.equal(seen.length, 1);
});

test("unsafe origin and redirects to another service are not configurable", () => {
  for (const endpoint of ["//other.example/api", "http://product.example/api", "/api?tracking=1", "/api#part"]) {
    assert.throws(() => createObservation({ ports, baseURL, endpoint, fetcher: success }), /same-origin/);
  }
});

test("server route requires first-party origin and per-kind authorization", async () => {
  const hits = [];
  const handle = createObservationRoute({
    origin: baseURL,
    authorize: (request, kind) => kind === "feedback" && request.headers.get("x-test-session") === "ok",
    accept: async raw => { hits.push(raw); return { accepted: true, duplicate: false }; },
  });
  const req = (data, origin = "https://product.example", testSession = "ok") =>
    new Request(baseURL, {
      method: "POST",
      headers: { origin, "content-type": "application/json", "x-test-session": testSession },
      body: JSON.stringify(data),
    });
  const feedback = { kind: "feedback", id, port: "save", reason: "save-failed" };
  assert.equal((await handle(req(feedback, "https://other.example"))).status, 403);
  assert.equal((await handle(req(feedback, undefined, ""))).status, 403);
  assert.equal((await handle(req({ ...feedback, kind: "interaction" }))).status, 403);
  assert.equal((await handle(req({ ...feedback, extra: "x".repeat(1200) }))).status, 413);
  assert.equal(hits.length, 0);
  const accepted = await handle(req(feedback));
  assert.equal(accepted.status, 200);
  assert.deepEqual(await accepted.json(), { accepted: true, duplicate: false });
  assert.deepEqual(JSON.parse(hits[0]), feedback);
});
