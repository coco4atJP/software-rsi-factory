import assert from "node:assert/strict";
import { once } from "node:events";
import { existsSync } from "node:fs";
import { createRequire } from "node:module";
import test from "node:test";

const require = createRequire(new URL("../tester/package.json", import.meta.url));
const installed = existsSync(new URL("../tester/node_modules/playwright/index.mjs", import.meta.url));
const options = { skip: installed ? false : "run npm ci --prefix tester first", timeout: 60_000 };

async function fixture(t) {
  const { chromium } = require("playwright");
  const browser = await chromium.launch({ executablePath: process.env.FACTORY_TEST_CHROME });
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  await page.setContent('<style>button{position:absolute;left:400px;top:300px;width:200px;height:100px}</style>'
    + '<button onclick="document.title=event.clientX+\',\'+event.clientY">Save</button>'
    + '<button style="left:700px" onclick="document.title=\'wrong\'">Cancel</button>');
  return { page, target: page.getByRole("button", { name: "Save" }) };
}

test("Dexter v106 accepts only a predicted click on the chosen control", options, async t => {
  const { dexterClick } = await import("../tester/dexter.mjs");
  const { WebSocketServer } = require("ws");
  const { encode, decode } = require("@msgpack/msgpack");
  const { page, target } = await fixture(t);
  const ws = new WebSocketServer({ host: "127.0.0.1", port: 0, path: "/ws" });
  await once(ws, "listening");
  t.after(() => ws.close());
  const endpoint = "ws://127.0.0.1:" + ws.address().port + "/ws";
  let mode;
  let frames;
  ws.on("connection", socket => {
    let session_id;
    function send(type, data) { socket.send(encode({ type, ...data })); }
    socket.on("message", bytes => {
      const msg = decode(bytes);
      if (session_id) assert.equal(msg.session_id, session_id);
      switch (msg.type) {
        case "config":
          assert.equal(msg.protocol_version, 106);
          send("server_config", {
            protocol_version: mode === "incompatible" ? 105 : 106, model: "dexter-1-0.8b",
            control_hz: 30, image_schedule: { request_stride: 4 }, play: { button_threshold: 0.5 },
          });
          break;
        case "view":
          assert.deepEqual(msg.wanted, { x: 0, y: 0, w: 1280, h: 800 });
          send("view_set", { capture: msg.wanted });
          break;
        case "warmup":
          assert.equal(msg.frame[0], 255);
          send("warmup_done");
          break;
        case "session_begin":
          session_id = msg.session_id;
          send("session_ready", { session_id });
          break;
        case "instruction":
          assert.equal(msg.text, 'Click the "Save" button.');
          break;
        case "obs": {
          assert.ok(msg.frame.length > 100);
          assert.equal(msg.state.length, 5);
          const id = msg.frame_id;
          frames.push(id);
          send("obs_ack", { session_id, frame_id: id });
          if (msg.request) {
            const row = [(mode === "miss" ? 750 : 450) / 1279, 375 / 799, id ? 1 : 0, 0, 0];
            send("actions", {
              session_id: mode === "other-session" ? "other" : session_id,
              first_frame_id: id + 2, read_frame_id: mode === "stale" ? id - 1 : id,
              rows: Array(4).fill(row), step_status: mode === "impossible" ? "impossible" : "none",
            });
          }
          break;
        }
        case "session_end": send("session_ended", { session_id }); break;
        default: assert.fail("unexpected client message");
      }
    });
  });
  for (mode of ["incompatible", "other-session", "stale", "impossible", "miss"]) {
    frames = [];
    await assert.rejects(dexterClick(page, target, endpoint), /Dexter/);
    assert.equal(await page.title(), "");
    if (mode === "incompatible") assert.deepEqual(frames, []);
  }
  for (const address of ["ws://localhost:8765/ws", "ws://127.0.0.1:8765/ws?token=1", "ws://example.org:8765/ws"]) {
    await assert.rejects(dexterClick(page, target, address), /Dexter/);
  }
  mode = "hit";
  frames = [];
  await dexterClick(page, target, endpoint);
  assert.deepEqual(frames, [0, 2, 3, 4, 5]);
  assert.equal(await page.title(), "450,375");
});

test("optional Dexter checkpoint locates Save in a real browser", {
  ...options, timeout: 100_000, skip: options.skip || !process.env.FACTORY_TEST_DEXTER,
}, async t => {
  const { dexterClick } = await import("../tester/dexter.mjs");
  const { page, target } = await fixture(t);
  await dexterClick(page, target, process.env.FACTORY_TEST_DEXTER);
  assert.match(await page.title(), /^\d+,\d+$/);
});
