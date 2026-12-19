import { createFrictionCollector } from "./browser-friction.mjs";
import { mountFeedback } from "./user-feedback.mjs";

const validPort = /^[a-z0-9][a-z0-9_-]{0,63}$/;

// No remote collector secrets, global listeners, device IDs, or persistent browser queue.
export function createObservation({
  ports,
  endpoint = "/api/observation",
  baseURL = globalThis.location?.href,
  fetcher = globalThis.fetch?.bind(globalThis),
  newId,
  now,
} = {}) {
  const base = new URL(baseURL);
  const url = new URL(endpoint, base);
  if (!["https:", "http:"].includes(base.protocol) || base.origin !== url.origin ||
      url.username || url.password || url.search || url.hash || typeof fetcher !== "function") {
    throw new TypeError("use a same-origin observation route without query or fragment");
  }
  const configured = new Map(Object.entries(ports ?? {}));
  if (!configured.size || configured.size > 24 ||
      [...configured.keys()].some(port => !validPort.test(port))) {
    throw new TypeError("configure 1–24 fixed observation ports");
  }
  const collector = createFrictionCollector({ areas: [...configured.keys()], now, newId });
  let consent = null;
  let inFlight = 0;
  async function post(data, signal) {
    const response = await fetcher(url.href, {
      method: "POST",
      credentials: "same-origin",
      mode: "same-origin",
      redirect: "error",
      referrerPolicy: "no-referrer",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
      signal,
    });
    if (!response.ok || (await response.json()).accepted !== true) {
      throw new Error("observation not accepted");
    }
  }
  function record(method, port) {
    if (!consent) return;
    try {
      collector[method](port);
    } catch {
      // For example, a non-HTTPS context cannot create an ID. Never break the host action.
      return;
    }
    for (const row of collector.drain()) {
      if (inFlight >= 4) break;
      inFlight++;
      // Signals are best-effort. Failures do not block or retry the product action.
      void post({ kind: "interaction", id: row.event_id, port: row.area, code: row.code },
        consent.signal).catch(() => {}).finally(() => { inFlight--; });
    }
  }
  return {
    mountFeedback(container, port, labels = {}) {
      if (!configured.has(port)) throw new TypeError("unknown observation port");
      const spec = configured.get(port);
      return mountFeedback(container, {
        port,
        reasons: spec.reasons,
        labels: {
          title: spec.label,
          reason: "どこで困りましたか？",
          send: "送る",
          done: "報告を受け付けました。",
          retry: "届きませんでした。もう一度送れます。",
          ...labels,
        },
        submit: data => post({ kind: "feedback", ...data }),
      });
    },
    setInteractionConsent(enabled) {
      if (enabled === true && !consent) {
        consent = new AbortController();
        collector.setConsent(true);
      } else if (enabled !== true && consent) {
        consent.abort();
        consent = null;
        collector.setConsent(false);
      }
    },
    press(port) { record("press", port); },
    blocked(port) { record("blocked", port); },
  };
}
