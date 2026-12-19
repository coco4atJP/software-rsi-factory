// Tester-only, first-party browser module. Nothing here transmits, transcribes,
// caches to disk, or starts without the tester's explicit action.
export const CAPTURE_LIMITS = Object.freeze({
  clipMs: 10_000, intervalMs: 30_000, ttlMs: 60_000,
  maxClips: 3, maxClipBytes: 6 * 1024 * 1024, sessionMs: 5 * 60_000,
});
const MAX_LATE_MS = 1500;
const DISPLAY_OPTIONS = {
  video: { displaySurface: "browser", frameRate: { ideal: 10, max: 15 }, width: { ideal: 1280 } },
  audio: false,
  systemAudio: "exclude",
  selfBrowserSurface: "include",
  surfaceSwitching: "exclude",
};
function stopTracks(tracks) {
  for (const track of tracks) track.stop();
}
function elapsedClock() {
  const wall = Date.now();
  const mono = globalThis.performance.now();
  return () => Math.max(Date.now() - wall, globalThis.performance.now() - mono);
}

export function createTesterCapture({
  media = globalThis.navigator?.mediaDevices,
  Recorder = globalThis.MediaRecorder,
  Stream = globalThis.MediaStream,
  schedule = globalThis.setTimeout.bind(globalThis),
  cancel = globalThis.clearTimeout.bind(globalThis),
  now = elapsedClock(),
  onUpdate = () => {},
  onClip = null,
} = {}) {
  const limits = CAPTURE_LIMITS;
  const supported = Boolean(media?.getDisplayMedia && Recorder && Stream);
  let session = null;
  let phase = "idle";
  let ring = [];
  let sequence = 0;
  let expiry;
  function prune() {
    ring = ring.filter(x => now() < x.expiresAt);
  }
  function snapshot() {
    prune();
    return { phase, active: session !== null, clips: ring.map(({ blob, ...metadata }) => metadata) };
  }
  function update(next) {
    phase = next;
    onUpdate(snapshot());
  }
  function scheduleExpiry() {
    cancel(expiry);
    if (!ring.length) return;
    expiry = schedule(() => {
      prune();
      scheduleExpiry();
      update(phase);
    }, Math.max(0, ring[0].expiresAt - now()));
  }
  function discardClip(s) {
    const clip = s.clip;
    if (!clip) return;
    s.clip = null;
    cancel(clip.timer);
    // Drop queued chunks and listeners before stop() can deliver its final data.
    clip.detach();
    clip.chunks.length = 0;
    if (clip.recorder.state !== "inactive") {
      try { clip.recorder.stop(); } catch { /* The track may already have ended. */ }
    }
  }
  function stop(next = "stopped", clear = false) {
    const s = session;
    session = null;
    if (s) {
      s.abort.abort();
      cancel(s.deadlineTimer);
      cancel(s.nextTimer);
      discardClip(s);
      for (const track of s.tracks) track.removeEventListener("ended", s.ended);
      stopTracks(s.tracks);
    }
    if (clear) {
      ring = [];
      cancel(expiry);
    }
    update(next);
  }
  function tabStillSupported(s) {
    return s.screen?.readyState === "live" &&
      s.screen.getSettings().displaySurface === "browser" &&
      (!s.mic || s.mic.readyState === "live");
  }
  function takeClip(s) {
    if (session !== s) return;
    if (now() >= s.deadline) return stop("limit");
    if (!tabStillSupported(s)) return stop("ended");
    for (const track of s.tracks) track.enabled = true;
    const startedAt = now();
    const remaining = s.deadline - startedAt;
    // Do not start a clip that will run into the hard session limit.
    if (remaining < limits.clipMs) {
      for (const track of s.tracks) track.enabled = false;
      return update("waiting");
    }
    try {
      const recorder = new Recorder(s.stream, {
        videoBitsPerSecond: 1_500_000,
        audioBitsPerSecond: 64_000,
      });
      const clip = { recorder, chunks: [], bytes: 0, timer: undefined, complete: false, detach };
      function current() { return session === s && s.clip === clip; }
      function detach() {
        recorder.removeEventListener("dataavailable", onData);
        recorder.removeEventListener("error", onError);
        recorder.removeEventListener("stop", onStop);
      }
      function onData(event) {
        if (!current() || !event.data?.size) return;
        if (!tabStillSupported(s)) return stop("ended");
        if (now() - startedAt > limits.clipMs + MAX_LATE_MS) return stop("error");
        if (clip.bytes + event.data.size > limits.maxClipBytes) return stop("oversize");
        clip.bytes += event.data.size;
        clip.chunks.push(event.data);
      }
      function onError() {
        if (current()) stop("error");
      }
      function onStop() {
        if (!current()) return;
        cancel(clip.timer);
        detach();
        s.clip = null;
        for (const track of s.tracks) track.enabled = false;
        if (!clip.complete || !tabStillSupported(s)) return stop("ended");
        const expiresAt = startedAt + limits.ttlMs;
        if (clip.bytes > 0 && now() < expiresAt && now() - startedAt <= limits.clipMs + MAX_LATE_MS) {
          const blob = new Blob(clip.chunks, { type: recorder.mimeType || clip.chunks[0].type });
          if (onClip) {
            clip.chunks.length = 0;
            update("uploading");
            void Promise.resolve().then(() => onClip({ blob, signal: s.abort.signal })).then(() => {
              if (session !== s) return;
              s.nextTimer = schedule(() => takeClip(s), Math.max(0, startedAt + limits.intervalMs - now()));
              update("waiting");
            }).catch(() => {
              if (session === s) stop("upload-error");
            });
            return;
          }
          prune();
          ring.push({ id: ++sequence, blob, size: blob.size, expiresAt, mic: Boolean(s.mic) });
          ring = ring.slice(-limits.maxClips);
          scheduleExpiry();
        }
        clip.chunks.length = 0;
        s.nextTimer = schedule(() => takeClip(s), Math.max(0, startedAt + limits.intervalMs - now()));
        update("waiting");
      }
      s.clip = clip;
      recorder.addEventListener("dataavailable", onData);
      recorder.addEventListener("error", onError);
      recorder.addEventListener("stop", onStop);
      recorder.start(1000);
      clip.timer = schedule(() => {
        if (!current()) return;
        if (now() - startedAt > limits.clipMs + MAX_LATE_MS || !tabStillSupported(s)) {
          return stop("ended");
        }
        if (recorder.state !== "recording") return stop("error");
        clip.complete = true;
        clip.timer = schedule(() => { if (current()) stop("error"); }, MAX_LATE_MS);
        try { recorder.stop(); } catch { stop("error"); }
      }, limits.clipMs);
      update("recording");
    } catch {
      stop("error");
    }
  }
  function claimTracks(s, stream) {
    const tracks = stream.getTracks();
    if (session !== s) {
      stopTracks(tracks);
      return false;
    }
    s.tracks.push(...tracks);
    for (const track of tracks) {
      track.enabled = false;
      track.addEventListener("ended", s.ended, { once: true });
    }
    return true;
  }

  async function start({ mic = false } = {}) {
    if (session) return false; // including a picker already open
    if (!supported) { update("unsupported"); return false; }
    if (mic === true && !media.getUserMedia) { update("unsupported"); return false; }
    const s = { abort: new AbortController(), tracks: [], ended: () => { if (session === s) stop("ended"); } };
    session = s;
    ring = [];
    cancel(expiry);
    update("permission");
    try {
      // Called synchronously from the click path before the first await.
      const display = await media.getDisplayMedia(DISPLAY_OPTIONS);
      if (!claimTracks(s, display)) return false;
      s.screen = display.getVideoTracks()[0];
      if (!tabStillSupported(s) || display.getAudioTracks().length) {
        stop("tab-only");
        return false;
      }
      // No microphone request if the tester did not opt in separately.
      if (mic === true) {
        const input = await media.getUserMedia({ video: false, audio: true });
        if (!claimTracks(s, input)) return false;
        s.mic = input.getAudioTracks()[0];
        if (!s.mic || input.getVideoTracks().length || !tabStillSupported(s)) {
          stop("error");
          return false;
        }
      }
      s.stream = new Stream([s.screen, ...(s.mic ? [s.mic] : [])]);
      s.deadline = now() + limits.sessionMs;
      s.deadlineTimer = schedule(() => { if (session === s) stop("limit"); }, limits.sessionMs);
      takeClip(s);
      return session === s;
    } catch {
      if (session === s) stop("permission-error");
      return false;
    }
  }
  return {
    supported, start, snapshot,
    stop() { stop(); },
    clear() { stop("cleared", true); },
    getClip(id) {
      prune();
      return ring.find(x => x.id === id)?.blob ?? null;
    },
  };
}

const PHASE = {
  idle: "未開始", permission: "共有範囲の許可待ち", recording: "画面を録画中",
  waiting: "次のサンプルまで休止中", stopped: "収録を停止しました",
  cleared: "収録を停止し、未保存の記録を消去しました",
  "tab-only": "対象のブラウザタブだけを選び直してください",
  "permission-error": "画面またはマイクへの許可が得られませんでした",
  ended: "共有終了・画面切替・処理の遅延により停止しました",
  uploading: "サーバーへクリップを送信中", "upload-error": "クリップが送れなかったため収録を停止しました",
  limit: "5分で収録を停止しました", oversize: "記録サイズの上限に達したため停止しました",
  error: "収録できなかったため停止しました", unsupported: "このブラウザでは収録できません",
};

export function createTesterClipUploader({ endpoint, baseURL = globalThis.location?.href,
  fetcher = globalThis.fetch?.bind(globalThis), newId = () => globalThis.crypto.randomUUID() } = {}) {
  if (typeof endpoint !== "string" || !endpoint) throw new TypeError("set a tester upload route");
  const base = new URL(baseURL);
  const url = new URL(endpoint, base);
  if (!["https:", "http:"].includes(base.protocol) || url.origin !== base.origin || url.username ||
      url.password || url.search || url.hash || typeof fetcher !== "function") {
    throw new TypeError("use a first-party same-origin tester upload route");
  }
  return async ({ blob, signal }) => {
    const mime = blob.type.split(";")[0].toLowerCase();
    if (!["video/webm", "video/mp4"].includes(mime) || blob.size > CAPTURE_LIMITS.maxClipBytes) {
      throw new Error("unsupported tester clip");
    }
    const response = await fetcher(url.href, {
      method: "POST", credentials: "same-origin", mode: "same-origin", redirect: "error",
      referrerPolicy: "no-referrer",
      headers: { "content-type": mime, "x-factory-clip": newId() },
      body: blob,
      signal: AbortSignal.any([signal, AbortSignal.timeout(30_000)]),
    });
    if (response.status !== 202 || (await response.json()).accepted !== true) {
      throw new Error("tester clip upload failed");
    }
  };
}

export function mountTesterCapture(container, { endpoint } = {}) {
  const doc = container.ownerDocument;
  const win = doc.defaultView;
  const panel = doc.createElement("section");
  const make = (tag, copy, parent = panel) => {
    const el = doc.createElement(tag);
    if (copy) el.textContent = copy;
    parent.append(el);
    return el;
  };
  const button = (copy, parent = panel) => {
    const el = make("button", copy, parent);
    el.type = "button";
    return el;
  };
  make("h2", "テスター用・短時間収録");
  make("p", "このテストタブだけを選んでください。個人情報・他の人の会話・通知は録らないでください。");
  const onClip = endpoint ? createTesterClipUploader({ endpoint }) : null;
  make("p", onClip
    ? "30秒ごとに10秒だけ録画し、完成したクリップは同じサービスのサーバーに送ります。Issue化後または保存期限に削除します。"
    : "ローカルデモ：30秒ごとに10秒だけ録画。未保存の記録は端末内で開始から60秒以内に消えます。サーバーには送りません。");
  const label = make("label");
  const mic = make("input", "", label);
  mic.type = "checkbox";
  mic.checked = false;
  make("span", " マイクで自分の説明も収録する（任意）", label);
  const controls = make("p");
  const begin = button("このテストタブの収録を始める", controls);
  const end = button("停止", controls);
  const clear = button("停止して全部消す", controls);
  if (onClip) clear.hidden = true;
  const state = make("p");
  state.setAttribute("role", "status");
  const list = make("div");
  list.setAttribute("aria-label", "一時クリップ");
  const preview = make("video");
  preview.controls = true;
  preview.playsInline = true;
  preview.preload = "metadata";
  preview.style.maxWidth = "100%";
  preview.hidden = true;
  const save = button("確認したクリップを手元に保存");
  save.hidden = true;
  const warning = make("p", "手元に保存したファイルは自動消去されません。");
  warning.hidden = true;
  let selected;
  let previewURL;
  function clearPreview() {
    selected = undefined;
    preview.hidden = save.hidden = warning.hidden = true;
    if (previewURL) {
      preview.pause();
      preview.removeAttribute("src");
      preview.load();
      win.URL.revokeObjectURL(previewURL);
      previewURL = undefined;
    }
  }
  function update(view) {
    begin.disabled = !capture.supported || view.active;
    end.disabled = !view.active;
    mic.disabled = view.active;
    clear.disabled = !view.active && !view.clips.length;
    const audio = mic.checked && view.phase === "recording" ? "（マイクも録音中）" : "";
    state.textContent = (capture.supported ? PHASE[view.phase] : PHASE.unsupported) + audio;
    if (!view.clips.some(x => x.id === selected)) clearPreview();
    list.replaceChildren();
    for (const clip of view.clips.toReversed()) {
      const open = button(`クリップ ${clip.id} を確認（${clip.mic ? "マイクあり" : "画面のみ"}）`, list);
      open.addEventListener("click", () => {
        const blob = capture.getClip(clip.id);
        clearPreview();
        if (!blob) return update(capture.snapshot());
        if (capture.snapshot().active) capture.stop();
        selected = clip.id;
        previewURL = win.URL.createObjectURL(blob);
        preview.src = previewURL;
        preview.hidden = save.hidden = warning.hidden = false;
      });
    }
  }
  const capture = createTesterCapture({ onUpdate: update, onClip });
  begin.addEventListener("click", () => { if (!doc.hidden) void capture.start({ mic: mic.checked }); });
  end.addEventListener("click", capture.stop);
  clear.addEventListener("click", capture.clear);
  save.addEventListener("click", () => {
    const blob = capture.getClip(selected);
    if (!blob || !previewURL) return update(capture.snapshot());
    const link = doc.createElement("a");
    link.href = previewURL;
    link.download = `tester-clip-${selected}.${blob.type.startsWith("video/mp4") ? "mp4" : "webm"}`;
    link.click();
  });
  const visibility = () => {
    if (doc.hidden) {
      if (capture.snapshot().active) capture.stop();
      clearPreview();
    } else {
      update(capture.snapshot());
    }
  };
  doc.addEventListener("visibilitychange", visibility);
  win.addEventListener("pagehide", capture.clear);
  container.append(panel);
  update(capture.snapshot());
  return () => {
    doc.removeEventListener("visibilitychange", visibility);
    win.removeEventListener("pagehide", capture.clear);
    capture.clear();
    panel.remove();
  };
}
