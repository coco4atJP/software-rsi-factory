#!/usr/bin/python3 -I
"""Compile a pure scoring function and replay bounded cases in a fresh Wasm VM."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import signal
import subprocess
import sys
import tempfile

SIGNATURE = re.compile(
    r"\s*pub\s+fn\s+score\s*\(\s*kind\s*:\s*i32\s*,\s*slot\s*:\s*i32\s*,"
    r"\s*age\s*:\s*i32\s*,\s*successes\s*:\s*i32\s*,\s*failures\s*:\s*i32"
    r"\s*,?\s*\)\s*->\s*i32\s*\{(.*)\}\s*", re.ASCII | re.DOTALL
)
WORD = re.compile(r"[a-zA-Z_][a-zA-Z_0-9]*")
WORDS = frozenset("""
    kind slot age successes failures if else return let true false _
    x y z base weight penalty reward priority value risk total result
    min max abs saturating_abs saturating_add saturating_sub saturating_mul signum
""".split())
PRELUDE = """#![no_std]
#![allow(unused_variables)]
#[panic_handler]
fn panic(_: &core::panic::PanicInfo) -> ! { core::arch::wasm32::unreachable() }
#[unsafe(no_mangle)]
pub extern "C" fn run(k:i32, s:i32, a:i32, ok:i32, fail:i32) -> i32 {
    score(k, s, a, ok, fail)
}
"""
RUNNER = Path(__file__).resolve().with_suffix(".mjs")


def require(ok):
    if not ok:
        raise ValueError("invalid policy")


def check_source(source):
    # Positive lexical subset, then rustc type-checks the expression. In
    # particular no macros, attributes, module paths, other items or recursion.
    require(isinstance(source, str) and source.isascii() and len(source) <= 4096)
    match = SIGNATURE.fullmatch(source)
    require(match)
    body = match[1]
    require(re.fullmatch(r"[a-z_0-9 \t\r\n.{}()=;<>+*/%&|!\-]*", body))
    require(not re.search(r"//|/\*|\*/|\.\.|!(?!=)", body))
    require(all(word in WORDS for word in WORD.findall(body)))
    stack = []
    for ch in body:
        if ch in "({":
            require(len(stack) < 24)
            stack.append(")" if ch == "(" else "}")
        elif ch in ")}":
            require(stack and stack.pop() == ch)
    require(not stack)


def unique(pairs):
    require(len(pairs) == len(dict(pairs)))
    return dict(pairs)


def i32(value):
    return type(value) is int and -(2**31) <= value < 2**31


def run(command, cwd, payload, seconds):
    def limits():
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds))
        resource.setrlimit(resource.RLIMIT_FSIZE, (4 << 20, 4 << 20))
        if sys.platform == "linux":
            resource.setrlimit(resource.RLIMIT_AS, (2 << 30, 2 << 30))

    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": cwd, "TMPDIR": cwd}
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env=env, cwd=cwd, start_new_session=True, preexec_fn=limits
    ) as proc:
        try:
            out, _ = proc.communicate(payload, timeout=seconds)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            raise
        require(proc.returncode == 0)
        return out


def evaluate():
    raw = sys.stdin.buffer.read(65537)
    require(len(raw) <= 65536)
    data = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(data, dict) and set(data) == {"source", "cases"})
    check_source(data["source"])
    cases = data["cases"]
    require(isinstance(cases, list) and 1 <= len(cases) <= 512)
    for row in cases:
        require(isinstance(row, list) and len(row) == 5 and all(map(i32, row)))
    rustc, node = os.environ["RUSTC"], os.environ["NODE"]
    require(os.path.isabs(rustc) and os.path.isabs(node))

    with tempfile.TemporaryDirectory() as cwd:
        Path(cwd, "policy.rs").write_text(PRELUDE + data["source"], encoding="ascii")
        run([
            rustc, "policy.rs", "--edition=2024", "--crate-name=factory_policy",
            "--target=wasm32-unknown-unknown", "--crate-type=cdylib",
            "-Cpanic=abort", "-Coverflow-checks=yes", "-Ccodegen-units=1", "-Copt-level=s",
            "-Cstrip=symbols", "-Clink-arg=-zstack-size=65536",
            "-Clink-arg=--max-memory=262144", "-Clink-arg=--threads=1",
            "-o", "policy.wasm"
        ], cwd, b"", 7)
        with open(Path(cwd, "policy.wasm"), "rb") as module:
            wasm = module.read(262145)
        require(0 < len(wasm) <= 262144)
        packet = {"wasm": base64.b64encode(wasm).decode("ascii"), "cases": cases}
        out = run([
            node, "--disable-wasm-trap-handler", "--max-old-space-size=32",
            "--wasm-max-mem-pages=4", "--wasm-max-code-space-size-mb=32", str(RUNNER)
        ], cwd, json.dumps(packet).encode("ascii"), 2)
    scores = json.loads(out)
    require(isinstance(scores, list) and len(scores) == len(cases) and all(map(i32, scores)))
    return {"scores": scores, "wasm_sha256": hashlib.sha256(wasm).hexdigest()}


if __name__ == "__main__":
    try:
        print(json.dumps(evaluate(), separators=(",", ":")))
    except (OSError, KeyError, TypeError, ValueError, RecursionError, subprocess.SubprocessError):
        # rustc diagnostics can contain submitted text. Never forward them.
        sys.exit(22)
