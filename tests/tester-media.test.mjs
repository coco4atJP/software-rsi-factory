import test from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, readdir, rm } from "node:fs/promises";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { createTesterClipUploader } from "../adapters/tester-capture.mjs";
import { createTesterMediaInbox } from "../adapters/tester-media-node.mjs";

const id = "12345678-1234-1234-1234-123456789abc";
const otherId = "12345678-1234-1234-1234-123456789abd";
const origin = "https://product.example";
const fakeClip = new Blob([Uint8Array.of(0x1a, 0x45, 0xdf, 0xa3, 0, 1)], { type: "video/webm" });
const makeReq = (clip = fakeClip, source = origin, approved = "yes", clipId = id) =>
  new Request(origin + "/tester/clips", { method:"POST", body:clip,
    headers:{origin:source, "x-factory-clip":clipId, "x-test-allowed":approved} });

test("upload uses compressed clip, explicit server mode and same-origin only", async () => {
  assert.throws(() => createTesterClipUploader({ endpoint:"https://other.example/clips", baseURL:origin }));
  const controller = new AbortController();
  const upload = createTesterClipUploader({
    endpoint:"/tester/clips", baseURL:origin, newId:()=>id,
    fetcher:async (url, opts)=>{
      assert.equal(url, origin + "/tester/clips");
      assert.equal(opts.headers["x-factory-clip"], id);
      assert.equal(opts.headers["content-type"], "video/webm");
      assert.equal(opts.body, fakeClip);
      assert.equal(opts.redirect, "error");
      return Response.json({ accepted:true }, {status:202});
    },
  });
  await upload({ blob:fakeClip, signal:controller.signal });
});

test("raw media is authorized, bounded and removed only after Issue receipt or expiry", async () => {
  const directory = await mkdtemp(join(tmpdir(), "factory-media-"));
  let clock = 100_000;
  const inbox = createTesterMediaInbox({ directory, ttlMs:120_000, now:()=>clock });
  const accept = inbox.makeRoute({ origin, authorize:request=>request.headers.get("x-test-allowed")==="yes" });
  try {
    assert.equal((await accept(makeReq(fakeClip, "https://other.example"))).status, 403);
    assert.equal((await accept(makeReq(fakeClip, origin, "no"))).status, 403);
    assert.equal((await accept(makeReq(new Blob(["hello"], {type:"video/webm"})))).status, 422);
    assert.equal((await accept(makeReq(new Blob([new Uint8Array(6*1024*1024+1)], {type:"video/webm"})))).status, 413);
    assert.deepEqual(await readdir(directory), []);
    assert.equal((await accept(makeReq())).status, 202);
    assert.equal((await accept(makeReq())).status, 202);
    assert.deepEqual(await readdir(directory), [id]);
    assert.equal((await accept(makeReq(new Blob([Uint8Array.of(0x1a,0x45,0xdf,0xa3,9)], { type:"video/webm" })))).status, 409);
    const analyze = async args => {
      assert.equal(args.bytes.length, 6);
      assert.equal(args.mime,"video/webm");
      return {port:"save", reason:"save-failed"};
    };
    const retry = await inbox.processNext({ analyze, createIssue:async()=>({accepted:true}) });
    assert.equal(retry.state, "retry");
    assert.deepEqual(await readdir(directory), [id]);

    // The pending first clip must not block a later one.
    assert.equal((await accept(makeReq(fakeClip, origin, "yes", otherId))).status, 202);
    const issueId = "a".repeat(64);
    const completed = await inbox.processNext({ analyze, createIssue:async input=>{
      assert.equal(input.id, otherId);
      for (const field of ["bytes","mime"]) assert.equal(field in input, false);
      return {accepted:true, issue_id:issueId};
    } });
    assert.deepEqual(completed, {state:"complete",issueId});
    assert.deepEqual(await readdir(directory), [id]);
    clock += 120_001;
    await inbox.sweepExpired();
    assert.deepEqual(await readdir(directory), []);
    assert.equal((await inbox.processNext({analyze,createIssue:async()=>{throw Error("expired");}})).state,"empty");
  } finally {
    inbox.close();
    await rm(directory, {recursive:true, force:true});
  }
});
