// Dexter's thin-client protocol, restricted to one click on an explorer-selected
// element. No OS cursor, credentials, file access, drag, right click or scroll.
import { randomUUID } from "node:crypto";
import { once } from "node:events";
import { isIPv4 } from "node:net";
import { decode, encode } from "@msgpack/msgpack";
import WebSocket from "ws";

const version = 106;
const display = { x: 0, y: 0, w: 1280, h: 800 };

function requireValid(condition) {
  if (!condition) throw new Error("Dexter could not confirm a safe click");
}

function connection(endpoint) {
  const parts = typeof endpoint === "string" && /^ws:\/\/(127\.[0-9.]+|\[::1\]):([1-9]\d{0,4})\/ws$/.exec(endpoint);
  requireValid(parts && (parts[1] === "[::1]" || isIPv4(parts[1])) && Number(parts[2]) <= 65535);
  const socket = new WebSocket(endpoint, {
    handshakeTimeout: 3000, followRedirects: false, perMessageDeflate: false,
    maxPayload: 16 * 1024, agent: false,
  });
  // The acknowledgement and the prediction can arrive in the same TCP read.
  const queue = [];
  let wake;
  let closed = false;
  const stop = () => {
    closed = true;
    wake?.();
  };
  socket.on("close", stop).on("error", stop);
  socket.on("message", (bytes, binary) => {
    if (!binary || queue.length >= 4) return socket.terminate();
    queue.push(bytes);
    wake?.();
  });
  const deadline = setTimeout(() => socket.terminate(), 80_000);
  return {
    opened: once(socket, "open"),
    send(type, fields = {}) {
      requireValid(!closed && socket.readyState === WebSocket.OPEN);
      socket.send(encode({ type, ...fields }));
    },
    async read(type, session) {
      if (!closed && !queue.length) await new Promise(resolve => { wake = resolve; });
      wake = undefined;
      requireValid(!closed && queue.length);
      const data = decode(queue.shift(), { maxArrayLength: 32, maxMapLength: 32, maxStrLength: 256, maxBinLength: 0 });
      requireValid(data?.type === type && data.session_id === session);
      return data;
    },
    close() {
      clearTimeout(deadline);
      socket.terminate();
    },
  };
}

async function predict(page, label, endpoint) {
  const wire = connection(endpoint);
  const session_id = randomUUID();
  const screenshot = () => page.screenshot({ type: "jpeg", quality: 85, scale: "css", timeout: 2500 });
  try {
    await wire.opened;
    wire.send("config", {
      package_version: "0.1.2", platform: "linux", protocol_version: version, features: [],
    });
    const config = await wire.read("server_config");
    requireValid(config.protocol_version === version && config.model === "dexter-1-0.8b"
      && config.control_hz === 30 && config.image_schedule?.request_stride === 4
      && config.play?.button_threshold === 0.5);
    wire.send("view", { display, wanted: display });
    const view = await wire.read("view_set");
    requireValid(Object.keys(display).every(k => view.capture?.[k] === display[k]));

    let state = [0.5, 0.5, 0, 0, 0];
    await page.mouse.move(display.w / 2, display.h / 2);
    wire.send("warmup", { frame: await screenshot() });
    await wire.read("warmup_done");
    wire.send("session_begin", { session_id });
    await wire.read("session_ready", session_id);
    wire.send("instruction", { session_id, text: 'Click the "' + label + '" button.', frame_id: 0 });

    let frame_id = 0;
    async function observe(request) {
      wire.send("obs", { session_id, frame_id, frame: await screenshot(), state, t: frame_id / 30, request });
      requireValid((await wire.read("obs_ack", session_id)).frame_id === frame_id);
    }
    await observe(true);
    for (let batch = 0; batch < 12; batch++) {
      const move = await wire.read("actions", session_id);
      requireValid(move.read_frame_id === frame_id && move.first_frame_id === frame_id + 2
        && Array.isArray(move.rows) && move.rows.length === 4
        && [undefined, "none", "complete"].includes(move.step_status));
      frame_id = move.first_frame_id;
      for (const [index, row] of move.rows.entries()) {
        requireValid(Array.isArray(row) && row.length === 5 && row.every((v, i) =>
          Number.isFinite(v) && v >= (i === 4 ? -1 : 0) && v <= 1));
        const [nx, ny, left, right, scroll] = row;
        requireValid(right < 0.5 && Math.abs(scroll) < 0.5);
        const x = Math.round(nx * (display.w - 1));
        const y = Math.round(ny * (display.h - 1));
        await page.mouse.move(x, y);
        if (left >= 0.5) {
          wire.send("session_end", { session_id });
          await wire.read("session_ended", session_id);
          return { x, y };
        }
        state = [nx, ny, 0, 0, 0];
        if (index) frame_id++;
        await observe(index === move.rows.length - 1);
      }
      requireValid(move.step_status !== "complete");
    }
    throw new Error("Dexter click budget exhausted");
  } finally {
    wire.close();
  }
}

export async function dexterClick(page, locator, endpoint) {
  const size = page.viewportSize();
  requireValid(size?.width === display.w && size.height === display.h);
  const el = await locator.elementHandle({ timeout: 1500 });
  try {
    await el.scrollIntoViewIfNeeded({ timeout: 1500 });
    const label = await el.evaluate(node => (node.getAttribute("aria-label") || node.innerText
      || node.title || (["submit", "button"].includes(node.type) && node.value) || "")
      .replace(/[\s"\p{C}]+/gu, " ").trim().slice(0, 80));
    requireValid(label);
    const point = await predict(page, label, endpoint);
    // Bind to the original element even if a hover replaced the control.
    // Playwright rechecks actionability and hit testing at this exact offset.
    const position = await el.evaluate((node, { x, y }) => {
      if (!node.isConnected || !node.contains(document.elementFromPoint(x, y))) return null;
      const rect = node.getBoundingClientRect();
      return { x: x - rect.left - node.clientLeft, y: y - rect.top - node.clientTop };
    }, point);
    requireValid(position && position.x >= 0 && position.y >= 0);
    await el.click({ position, timeout: 1500 });
  } finally {
    await el.dispose();
  }
}
