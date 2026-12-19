// Only the trusted compiler starts this runner. Reuse compiled code, never
// memory or globals, between a draft and a control case.
import { readFileSync } from "node:fs";

const { wasm, cases } = JSON.parse(readFileSync(0, "utf8"));
const module = new WebAssembly.Module(Buffer.from(wasm, "base64"));
if (WebAssembly.Module.imports(module).length !== 0) process.exit(22);

const scores = cases.map(([point, attempt, prior, advice, text]) => {
  const { run, input, memory } = new WebAssembly.Instance(module, {}).exports;
  if (typeof run !== "function" || typeof input !== "function" ||
      !(memory instanceof WebAssembly.Memory) || memory.buffer.byteLength > 262144) {
    process.exit(22);
  }
  const bytes = Buffer.from(text, "utf8");
  if (bytes.length > 65536) process.exit(22);
  new Uint8Array(memory.buffer, input(), bytes.length).set(bytes);
  return run(point, attempt, prior, advice, bytes.length);
});
process.stdout.write(JSON.stringify(scores));
