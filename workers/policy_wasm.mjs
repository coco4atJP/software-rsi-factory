// A fresh process per replay. WebAssembly receives five i32s, no host imports.
import { readFileSync } from "node:fs";

const { wasm, cases } = JSON.parse(readFileSync(0, "utf8"));
const module = new WebAssembly.Module(Buffer.from(wasm, "base64"));
if (WebAssembly.Module.imports(module).length !== 0) process.exit(22);
const { run, memory } = new WebAssembly.Instance(module, {}).exports;
if (typeof run !== "function" || !(memory instanceof WebAssembly.Memory) ||
    memory.buffer.byteLength > 262144) process.exit(22);
const scores = cases.map((row) => run(...row));
process.stdout.write(JSON.stringify(scores));
