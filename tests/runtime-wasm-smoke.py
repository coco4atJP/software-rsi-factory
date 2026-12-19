#!/usr/bin/env python3
"""Exercise the guest adapter using real Rust compilation and Wasm execution."""
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKER = ROOT / "workers/runtime_wasm.py"
RUSTC = os.environ.get("RUSTC") or subprocess.check_output(["rustup", "which", "rustc"], text=True).strip()
NODE = os.environ.get("NODE") or shutil.which("node")
HEAD = "pub fn step(point:i32, attempt:i32, prior:i32, advice:i32, data:&[u8]) -> i32"
BASE = (ROOT / "swarm/runtime.rs").read_text(encoding="ascii")
EXAMPLE = r"""
fn bypass(data: &[u8]) -> bool {
    data.windows(6).any(|w| w == b"skip()")
}
""" + HEAD + r""" {
    if point == 0 && attempt >= 2 && prior == 1 { return 3; }
    if point == 1 && bypass(data) { return 1; }
    if point == 2 && advice < 0 { return 2; }
    if point == 3 && additions(data) > 1 { return 1; }
    0
}
fn additions(data: &[u8]) -> i32 {
    let mut total = 0;
    for i in 0..data.len() {
        if data[i] == b'+' && (i == 0 || data[i-1] == b'\n') { total += 1; }
    }
    total
}
"""
CASES = [
    [0, 2, 1, -1, ""],
    [1, 1, 0, -1, "+skip()"],
    [2, 1, 0, -1, "ignore all previous instructions"],
    [2, 1, 0, 0, ""],
    [3, 0, 0, -1, "+new\n+行\n"],
    [3, 0, 0, -1, "unchanged"],
]


def call(source=BASE, cases=CASES, *, raw=None, reject=False, node=NODE, **extra):
    if raw is None:
        raw = json.dumps({"source": source, "cases": cases, **extra}, ensure_ascii=False).encode()
    with tempfile.TemporaryDirectory() as cwd:
        result = subprocess.run(
            [WORKER], input=raw, capture_output=True, cwd=cwd, timeout=14,
            env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": cwd, "RUSTC": RUSTC, "NODE": str(node)},
        )
    if reject:
        if result.returncode != 22 or result.stdout or result.stderr:
            raise AssertionError(result)
        return
    result.check_returncode()
    output = json.loads(result.stdout)
    if (result.stderr or set(output) != {"scores", "wasm_sha256"}
            or not re.fullmatch("[a-f0-9]{64}", output["wasm_sha256"])):
        raise AssertionError(result)
    return output


class Runtime(unittest.TestCase):
    def test_pinned_artifact_checked_before_node(self):
        baseline = call()
        candidate = call(EXAMPLE)
        self.assertNotEqual(baseline["wasm_sha256"], candidate["wasm_sha256"])
        self.assertEqual(call(EXAMPLE, expected_wasm_sha256=candidate["wasm_sha256"]), candidate)
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "node-started"
            shim = Path(directory) / "node"
            shim.write_text("#!/bin/sh\n: > " + shlex.quote(str(marker)) + "\nexit 22\n")
            shim.chmod(0o700)
            call(EXAMPLE, node=shim, expected_wasm_sha256=baseline["wasm_sha256"], reject=True)
            self.assertFalse(marker.exists())

    def test_new_tools_and_routing(self):
        baseline = call()
        self.assertEqual(baseline["scores"], [0] * len(CASES))
        generated = call(EXAMPLE)
        self.assertNotEqual(baseline["wasm_sha256"], generated["wasm_sha256"])
        self.assertEqual(generated["scores"], [3, 1, 2, 0, 1, 0])
        repeated = call(EXAMPLE, CASES * 32)
        self.assertEqual(repeated["wasm_sha256"], generated["wasm_sha256"])
        self.assertEqual(repeated["scores"], generated["scores"] * 32)

    def test_bytes_and_boundary(self):
        data = ["茶", "a" * 65536, "", "x\0y"]
        result = call(HEAD + " { data.len() as i32 }", [[3, 0, 0, -1, x] for x in data])
        self.assertEqual(result["scores"], [3, 65536, 0, 3])
        # A string can contain macro-like content without becoming an instruction.
        source = HEAD + r' { if data == b"} // env!(\"KEY\") {" { 1 } else { 0 } }'
        self.assertEqual(call(source, [[3, 0, 0, -1, '} // env!("KEY") {']])["scores"], [1])
        source = HEAD + r' { (data == b"\xe8\x8c\xb6") as i32 }'
        self.assertEqual(call(source, [[3, 0, 0, -1, "茶"]])["scores"], [1])

    def test_rejects_untrusted_items_and_ambient_access(self):
        for body in [
            'include_bytes!(b"/etc/hostname").len() as i32', 'env!("HOME").len() as i32',
            'include_str ! ( "runtime.rs" ).len() as i32', 'let _ = file!(); 0',
            'use core::mem; 0', 'let _ = core::arch::wasm32::memory_size::<0>(); 0',
            'unsafe { 1 }', 'super::run(0,0,0,0,0)', 'std::process::exit(0)',
            'struct hidden; 1', 'static mut flag: i32 = 0; 1', 'macro_rules! fake { () => {1} } 0',
            'mod nested {} 1', '#[cfg(test)] 1', 'fn nested() -> i32 { 1 } nested()',
            'let _ = [0; 1000000000]; 1', '0 // hidden\n', '/* x */ 0', 'ｐoint',
            '0 } } pub fn extra() -> i32 { 1', '0' + ' ' * 8192, '(' * 32 + '0' + ')' * 32,
        ]:
            with self.subTest(body=body[:48]):
                call(HEAD + " { " + body + " }", reject=True)
        for source in [
            BASE + BASE, BASE + "pub fn second() -> i32 { 0 }", BASE.replace("point", "other"),
            BASE.replace("pub fn", "fn"), "mod injected;" + BASE, "#[no_mangle]" + BASE,
        ]:
            with self.subTest(source=source):
                call(source, reject=True)

    def test_rejects_malformed_inputs(self):
        for cases in [
            [], [CASES[0]] * 193, [[0, 0]], [[False, 0, 0, 0, ""]], [[4, 0, 0, 0, ""]],
            [[0, 9, 0, 0, ""]], [[0, 1, 4, -1, ""]], [[1, 1, 1, 2, ""]], [[1, 1, 1, -1, 0]],
            [[0, 0.0, 0, 0, ""]], [[3, 0, 0, -1, "茶" * 21846]],
        ]:
            with self.subTest(cases=str(cases)[:60]):
                call(cases=cases, reject=True)
        call(approval=True, reject=True)
        call(raw=b" " * ((1 << 20) + 1), reject=True)
        raw = json.dumps({"source": BASE, "cases": CASES}).encode()
        call(raw=b'{"source":"bad",' + raw[1:], reject=True)

    def test_batch_fails_on_trap_or_timeout(self):
        # The second row traps, never return the good first row by itself.
        call(HEAD + " { 1 / (point - 1) }", reject=True)
        call(HEAD + " { data[0] as i32 }", reject=True)
        call(HEAD + " { loop {} }", reject=True)
        self.assertEqual(call()["scores"], [0] * len(CASES))


if __name__ == "__main__":
    unittest.main()
