import assert from "node:assert/strict";
import test from "node:test";
import { createFrictionCollector } from "../adapters/browser-friction.mjs";

test("off by default; opt-in produces only symbolic events and revocation clears", () => {
  let time = 0, id = 0;
  const sensor = createFrictionCollector({
    areas: ["checkout"], now: () => time, newId: () => "test-" + ++id,
  });
  sensor.blocked("checkout");
  assert.deepEqual(sensor.drain(), []);
  sensor.setConsent(true);
  sensor.press("checkout");
  time = 150;
  sensor.press("other");
  sensor.press("checkout");
  assert.deepEqual(sensor.drain(), []);
  time = 300;
  sensor.press("checkout");
  sensor.press("checkout");
  assert.deepEqual(sensor.drain(), [{
    event_id: "test-1", source: "interaction", area: "checkout", code: "repeated-press",
  }]);
  sensor.blocked("checkout");
  sensor.setConsent(false);
  assert.deepEqual(sensor.drain(), []);
});

test("ordinary spaced presses do not trigger and blocked signals rate limit", () => {
  let time = 0, id = 0;
  const sensor = createFrictionCollector({
    areas: ["checkout"], now: () => time, newId: () => "test-" + ++id,
  });
  sensor.setConsent(true);
  for (let i = 0; i < 5; i++, time += 800) sensor.press("checkout");
  assert.deepEqual(sensor.drain(), []);
  sensor.blocked("unknown");
  sensor.blocked("checkout");
  time += 1999;
  sensor.blocked("checkout");
  time++;
  sensor.blocked("checkout");
  assert.deepEqual(sensor.drain().map(event => event.code), ["blocked-action", "blocked-action"]);
});
