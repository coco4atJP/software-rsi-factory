// Local-only UX observation. Attach to explicitly chosen controls, never a global input listener.
export function createFrictionCollector({
  areas,
  now = () => performance.now(),
  newId = () => crypto.randomUUID(),
} = {}) {
  if (!Array.isArray(areas) || areas.length === 0 || areas.length > 64 ||
      areas.some(area => typeof area !== "string" || !/^[a-z0-9][a-z0-9_-]{0,63}$/.test(area))) {
    throw new TypeError("provide a bounded list of fixed area codes");
  }
  const allowed = new Set(areas);
  const recent = new Map();
  const last = new Map();
  const buffer = [];
  let consent = false;
  function emit(area, code, time) {
    const group = area + ":" + code;
    if (time - (last.get(group) ?? -Infinity) < 2000 || buffer.length >= 128) return;
    buffer.push({ event_id: newId(), source: "interaction", area, code });
    last.set(group, time);
  }
  return {
    setConsent(value) {
      consent = value === true;
      if (!consent) {
        recent.clear();
        last.clear();
        buffer.length = 0;
      }
    },
    press(area) {
      if (!consent || !allowed.has(area)) return;
      const time = now();
      const presses = (recent.get(area) ?? []).filter(t => time - t <= 700).slice(-2);
      presses.push(time);
      recent.set(area, presses);
      if (presses.length === 3) emit(area, "repeated-press", time);
    },
    blocked(area) {
      if (consent && allowed.has(area)) emit(area, "blocked-action", now());
    },
    drain() {
      return buffer.splice(0);
    },
  };
}
