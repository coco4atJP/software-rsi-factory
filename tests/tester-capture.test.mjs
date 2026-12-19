import test from "node:test";
import assert from "node:assert/strict";
import { CAPTURE_LIMITS, createTesterCapture } from "../adapters/tester-capture.mjs";

class Track extends EventTarget {
  readyState = "live";
  enabled = true;
  constructor(kind, surface = "browser") {
    super();
    this.kind = kind;
    this.surface = surface;
  }
  getSettings() { return this.surface === null ? {} : { displaySurface: this.surface }; }
  stop() { this.readyState = "ended"; }
  endFromBrowser() { this.stop(); this.dispatchEvent(new Event("ended")); }
}
class Stream {
  constructor(tracks) { this.tracks = tracks; }
  getTracks() { return this.tracks; }
  getAudioTracks() { return this.tracks.filter(x => x.kind === "audio"); }
  getVideoTracks() { return this.tracks.filter(x => x.kind === "video"); }
}
function fake({ display, audio, behavior } = {}) {
  let time = 0;
  let timer = 0;
  const timers = new Map();
  const calls = [];
  const recordings = [];
  const video = new Track("video");
  const mic = new Track("audio");
  class Recorder extends EventTarget {
    state = "inactive";
    mimeType = "video/webm";
    constructor(stream) {
      super();
      this.stream = stream;
      recordings.push(this);
    }
    start(ms) {
      this.state = "recording";
      this.timeslice = ms;
    }
    addBytes(blob) {
      const event = new Event("dataavailable");
      Object.defineProperty(event, "data", { value: blob });
      this.dispatchEvent(event);
    }
    stop() {
      this.state = "inactive";
      if (behavior === "no-finalize") return;
      this.addBytes(new Blob(["tail"]));
      this.dispatchEvent(new Event("stop"));
    }
  }
  const capture = createTesterCapture({
    Recorder, Stream,
    media: {
      getDisplayMedia(options) {
        calls.push(["display", options]);
        return display ? display() : Promise.resolve(new Stream([video]));
      },
      getUserMedia(options) {
        calls.push(["mic", options]);
        return audio ? audio() : Promise.resolve(new Stream([mic]));
      },
    },
    now: () => time,
    schedule(fn, delay) {
      const id = ++timer;
      timers.set(id, { fn, at: time + delay });
      return id;
    },
    cancel(id) { timers.delete(id); },
  });
  return {
    capture, video, mic, calls, recordings,
    advance(ms) {
      const end = time + ms;
      while (true) {
        const next = [...timers].sort((a, b) => a[1].at - b[1].at)[0];
        if (!next || next[1].at > end) break;
        const [id, { fn, at }] = next;
        timers.delete(id);
        time = at;
        fn();
      }
      time = end;
    },
    jumpWithoutTimers(ms) { time += ms; },
  };
}
const { clipMs, intervalMs, ttlMs, maxClips, maxClipBytes, sessionMs } = CAPTURE_LIMITS;

test("requires an explicit start; screen only and no system audio by default", async () => {
  const f = fake();
  f.advance(ttlMs);
  assert.equal(f.capture.snapshot().phase, "idle");
  assert.deepEqual(f.calls, []);
  assert.equal(await f.capture.start(), true);
  assert.equal(f.calls.length, 1);
  assert.equal(f.calls[0][1].audio, false);
  assert.equal(f.calls[0][1].surfaceSwitching, "exclude");
  assert.deepEqual(f.recordings[0].stream.getTracks(), [f.video]);
  f.capture.stop();
  assert.equal(f.video.readyState, "ended");
  assert.deepEqual(f.capture.snapshot().clips, []);
});

test("independent short samples, pause tracks, expire from clip start", async () => {
  const f = fake();
  await f.capture.start({ mic: true });
  assert.deepEqual(f.calls[1], ["mic", { audio: true, video: false }]);
  assert.deepEqual(f.recordings[0].stream.getTracks(), [f.video, f.mic]);
  assert.equal(f.recordings[0].timeslice, 1000);
  f.recordings[0].addBytes(new Blob(["head"]));
  f.advance(clipMs);
  const [first] = f.capture.snapshot().clips;
  assert.equal(first.mic, true);
  assert.equal(await f.capture.getClip(first.id).text(), "headtail");
  assert.equal(f.capture.snapshot().phase, "waiting");
  assert.equal(f.mic.enabled, false);
  assert.equal(f.video.enabled, false);
  f.advance(intervalMs - clipMs - 1);
  assert.equal(f.recordings.length, 1);
  f.advance(1);
  assert.equal(f.recordings.length, 2);
  assert.equal(f.mic.enabled, true);
  f.recordings[1].addBytes(new Blob(["new"]));
  f.advance(clipMs);
  assert.equal(f.capture.snapshot().clips.length, 2);
  assert.equal(await f.capture.getClip(f.capture.snapshot().clips[1].id).text(), "newtail");
  f.advance(ttlMs - intervalMs - clipMs);
  assert.equal(f.capture.getClip(first.id), null);
  assert.ok(f.capture.snapshot().clips.length <= maxClips);
  f.capture.clear();
  assert.equal(f.mic.readyState, "ended");
  assert.equal(f.video.readyState, "ended");
  assert.deepEqual(f.capture.snapshot().clips, []);
});

test("expiry is checked even if timers did not run", async () => {
  const f = fake();
  await f.capture.start();
  f.advance(clipMs);
  const [first] = f.capture.snapshot().clips;
  f.jumpWithoutTimers(ttlMs - clipMs);
  assert.equal(f.capture.getClip(first.id), null);
  assert.deepEqual(f.capture.snapshot().clips, []);
  f.capture.clear();
});

test("rejects fullscreen/window/unknown screen types without asking for mic", async () => {
  for (const surface of ["window", "monitor", null]) {
    const track = new Track("video", surface);
    const f = fake({ display: async () => new Stream([track]) });
    assert.equal(await f.capture.start({ mic: true }), false);
    assert.equal(f.capture.snapshot().phase, "tab-only");
    assert.equal(track.readyState, "ended");
    assert.equal(f.calls.length, 1);
    assert.equal(f.recordings.length, 0);
  }
});

test("clearing a pending picker safely releases a late permission grant", async () => {
  let grant;
  const f = fake({ display: () => new Promise(resolve => { grant = resolve; }) });
  const started = f.capture.start({ mic: true });
  assert.equal(await f.capture.start(), false);
  f.capture.clear();
  grant(new Stream([f.video]));
  assert.equal(await started, false);
  assert.equal(f.video.readyState, "ended");
  assert.equal(f.calls.length, 1);
  assert.equal(f.capture.snapshot().phase, "cleared");
});

test("ending tab sharing during mic permission also discards the late mic grant", async () => {
  let grant;
  const f = fake({ audio: () => new Promise(resolve => { grant = resolve; }) });
  const started = f.capture.start({ mic: true });
  await Promise.resolve();
  f.video.endFromBrowser();
  assert.equal(f.capture.snapshot().phase, "ended");
  grant(new Stream([f.mic]));
  assert.equal(await started, false);
  assert.equal(f.mic.readyState, "ended");
});

test("microphone permission denial stops screen instead of falling back silently", async () => {
  const f = fake({ audio: async () => { throw new Error("denied"); } });
  assert.equal(await f.capture.start({ mic: true }), false);
  assert.equal(f.video.readyState, "ended");
  assert.equal(f.recordings.length, 0);
  assert.equal(f.capture.snapshot().phase, "permission-error");
});

test("oversize or recorder malfunction stops all tracks without saving current data", async () => {
  const f = fake();
  await f.capture.start({ mic: true });
  f.recordings[0].addBytes(new Blob([new Uint8Array(maxClipBytes + 1)]));
  assert.equal(f.capture.snapshot().phase, "oversize");
  assert.deepEqual(f.capture.snapshot().clips, []);
  assert.equal(f.mic.readyState, "ended");
  const hung = fake({ behavior: "no-finalize" });
  await hung.capture.start();
  hung.advance(clipMs + 1500);
  assert.equal(hung.capture.snapshot().phase, "error");
  assert.equal(hung.video.readyState, "ended");
});

test("session limit stops all tracks, accumulated clips never exceed configured limit", async () => {
  const f = fake();
  await f.capture.start({ mic: true });
  for (let lived = 0; lived < sessionMs; lived += clipMs) {
    f.advance(clipMs);
    assert.ok(f.capture.snapshot().clips.length <= maxClips);
  }
  assert.equal(f.capture.snapshot().phase, "limit");
  assert.equal(f.capture.snapshot().active, false);
  assert.equal(f.video.readyState, "ended");
  assert.equal(f.mic.readyState, "ended");
  f.advance(ttlMs);
  assert.deepEqual(f.capture.snapshot().clips, []);
});
