#!/usr/bin/env python3
"""Exercise the exact worker boundary with a real compiler and real Wasm."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKER = ROOT / "workers/policy_wasm.py"
BASE = (ROOT / "swarm/policy.rs").read_text()
HEADER = BASE.split("{", 1)[0]
EXAMPLE = HEADER + """{
    let weight = failures.saturating_sub(successes);
    if kind == 0 { weight } else if kind == 1 { age } else { slot }
}
"""
CASES = [[0, 2, 0, 4, 1], [1, 3, 5, 2, 6], [2, 9, 6, 3, 1]]


def worker(source=BASE, cases=CASES, raw=None, ok=True, **extra):
    rustc = os.environ.get("RUSTC") or subprocess.check_output(
        ["rustup", "which", "rustc"], text=True
    ).strip()
    node = os.environ.get("NODE") or shutil.which("node")
    if raw is None:
        raw = json.dumps({"source": source, "cases": cases, **extra}).encode()
    with tempfile.TemporaryDirectory() as cwd:
        result = subprocess.run(
            [WORKER], input=raw, capture_output=True, timeout=12, cwd=cwd,
            env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": cwd, "RUSTC": rustc, "NODE": node}
        )
    if not ok:
        if result.returncode != 22 or result.stdout or result.stderr:
            raise AssertionError(result)
        return
    result.check_returncode()
    actual = json.loads(result.stdout)
    if (set(actual) != {"scores", "wasm_sha256"} or result.stderr
            or not re.fullmatch("[0-9a-f]{64}", actual["wasm_sha256"])):
        raise AssertionError(result)
    return actual


class Replay(unittest.TestCase):
    def test_real_rust_and_replay(self):
        baseline = worker()
        self.assertEqual(baseline["scores"], [2, 0, 0])
        candidate = worker(EXAMPLE)
        self.assertEqual(candidate["scores"], [-3, 5, 9])
        self.assertNotEqual(candidate["wasm_sha256"], baseline["wasm_sha256"])
        self.assertEqual(worker(EXAMPLE), candidate)
        boundary = worker(EXAMPLE, [[0, 0, 0, -(2**31), 1]] * 512)
        self.assertEqual(boundary["scores"], [2**31 - 1] * 512)
        self.assertEqual(boundary["wasm_sha256"], candidate["wasm_sha256"])

    def test_no_host_or_arbitrary_rust(self):
        for body in [
            'include_str!("source")', 'env!("HOME")', "unsafe { 1 }",
            "std::process::exit(0)", "loop {}", "score(1)", "type x = i32; 1",
            "fn x() -> i32 { 1 } x()", "#[cfg(test)] 1", "/* comment */ 0",
            "return 0; } pub fn x() -> i32 { 0", "0 // comment\n", "ｋind",
            "0" + " " * 4096, "1" + "()" * 4096, "(" * 25 + "0" + ")" * 25
        ]:
            with self.subTest(body=body[:40]):
                worker(HEADER + "{" + body + "}", ok=False)

    def test_bad_inputs_and_runtime_traps(self):
        for cases in [[], CASES * 171, [[1, 2]], [[0, 0, 0, 0, True]],
                      [[0, 0, 0, 0, 2**31]], [[0, 0, 0, 0, 0.0]]]:
            worker(cases=cases, ok=False)
        worker(label="hidden test", ok=False)
        worker(raw=b" " * 65537, ok=False)
        worker(raw=b'{"source":"a","source":"b","cases":[]}', ok=False)
        worker(HEADER + "{ if }", ok=False)
        # Failure of any one row rejects the entire batch, including good rows.
        worker(HEADER + "{ 1 / kind }", list(reversed(CASES)), ok=False)
        worker(HEADER + "{ slot + 1 }", [[1, 2**31 - 1, 0, 0, 0]], ok=False)


if __name__ == "__main__":
    unittest.main()
