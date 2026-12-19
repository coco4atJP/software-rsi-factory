#!/usr/bin/python3 -I
"""Compile only guest functions. The guest receives a fresh byte slice and four integers."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

# -I excludes user packages, PYTHONPATH and the working directory. Import only
# from the operator-installed directory shared by both compiler adapters.
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from policy_wasm import i32, require, run, unique

RUNNER = Path(__file__).resolve().with_suffix(".mjs")
PRELUDE = """#![no_std]
#![allow(dead_code, unused_variables)]
#[panic_handler]
fn panic(_: &core::panic::PanicInfo) -> ! { core::arch::wasm32::unreachable() }
static mut INPUT: [u8; 65536] = [0; 65536];
#[unsafe(no_mangle)]
pub extern "C" fn input() -> *mut u8 {
    core::ptr::addr_of_mut!(INPUT).cast()
}
#[unsafe(no_mangle)]
pub extern "C" fn run(point:i32, attempt:i32, prior:i32, advice:i32, len:usize) -> i32 {
    if len > 65536 { core::arch::wasm32::unreachable() }
    // The VM copies the bytes before this single invocation. No imports,
    // concurrent execution, reentry or mutable access from the guest.
    let data = unsafe { core::slice::from_raw_parts(input(), len) };
    guest::step(point, attempt, prior, advice, data)
}
#[forbid(unsafe_code)]
mod guest {
"""

FUNCTION = re.compile(
    r"\s*(?P<public>pub\s+)?fn\s+(?P<name>[a-z_][a-z_0-9]*)\s*"
    r"\((?P<args>[^()]*)\)\s*->\s*(?P<result>bool|i32|usize|u8)\s*\{", re.ASCII
)
ARG = re.compile(r"\s*[a-z_][a-z_0-9]*\s*:\s*(?:i32|bool|usize|u8|&\s*\[\s*u8\s*\])\s*")
STEP_ARGS = ["point:i32", "attempt:i32", "prior:i32", "advice:i32", "data:&[u8]"]
# Byte literals are data, even when they contain braces or macro-like text.
# Exclude attributes, raw strings, comments, paths, macros and item definitions.
TOKEN = re.compile(
    r"""b"(?:[^"\\\x00-\x1f\x7f]|\\(?:[\\'"nrt0]|x[a-fA-F0-9]{2}))*"|"""
    r"""b'(?:[^'\\\x00-\x1f\x7f]|\\(?:[\\'"nrt0]|x[a-fA-F0-9]{2}))'|"""
    r"[a-z_][a-z_0-9]*|0x[a-fA-F0-9_]+|[0-9][0-9_]*|!=|[ \t\r\n]+|"
    r"[{}()\[\].,:;=<>+*%&|^!\-]|/(?![/*])"
)
ITEMS = frozenset("""
    const enum extern fn impl macro macro_rules mod pub static struct trait
    type union unsafe use crate super self
""".split())
OPEN = {"(": ")", "{": "}", "[": "]"}


def body_end(source, pos):
    stack = ["}"]
    previous = ""
    while stack:
        match = TOKEN.match(source, pos)
        require(match)
        token = match[0]
        pos = match.end()
        if token.isspace():
            continue
        require(token not in ITEMS)
        # Only prefix logical negation. A path followed by ! could call a macro.
        if token == "!":
            require(previous in ("", "if", "while", "return", "(", "{", "=", ",", "&", "|"))
        if token == ":":
            require(previous != ":")
        if token == ";":
            require(stack[-1] != "]")  # no array repetition with huge static sizes
        if token in OPEN:
            require(len(stack) < 32)
            stack.append(OPEN[token])
        elif token in (")", "}", "]"):
            require(stack.pop() == token)
        previous = token
    return pos


def check_source(source):
    require(isinstance(source, str) and source.isascii() and 1 <= len(source) <= 8192)
    source = source.rstrip()
    pos = 0
    names = set()
    while pos < len(source):
        header = FUNCTION.match(source, pos)
        require(header)
        name = header["name"]
        require(name not in names and len(names) < 32)
        names.add(name)
        args = header["args"].strip().removesuffix(",")
        args = args.split(",") if args else []
        require(all(ARG.fullmatch(arg) for arg in args))
        require(bool(header["public"]) == (name == "step"))
        if name == "step":
            require(header["result"] == "i32")
            require(["".join(arg.split()) for arg in args] == STEP_ARGS)
        pos = body_end(source, header.end())
    require("step" in names)


def evaluate():
    raw = sys.stdin.buffer.read((1 << 20) + 1)
    require(len(raw) <= 1 << 20)
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    require(isinstance(data, dict) and set(data) in (
        {"source", "cases"}, {"source", "cases", "expected_wasm_sha256"}))
    if "expected_wasm_sha256" in data:
        expected = data["expected_wasm_sha256"]
        require(isinstance(expected, str) and re.fullmatch(r"[0-9a-f]{64}", expected))
    check_source(data["source"])
    cases = data["cases"]
    require(isinstance(cases, list) and 1 <= len(cases) <= 192)
    for row in cases:
        require(isinstance(row, list) and len(row) == 5 and all(map(i32, row[:4])))
        point, attempt, prior, advice, text = row
        require(0 <= point <= 3 and 0 <= attempt <= 8 and 0 <= prior <= 3 and -1 <= advice <= 1)
        require(isinstance(text, str) and len(text.encode("utf-8")) <= 65536)
    rustc, node = os.environ["RUSTC"], os.environ["NODE"]
    require(os.path.isabs(rustc) and os.path.isabs(node))
    with tempfile.TemporaryDirectory() as cwd:
        Path(cwd, "runtime.rs").write_text(PRELUDE + data["source"] + "\n}\n", encoding="ascii")
        run([
            rustc, "runtime.rs", "--edition=2024", "--crate-name=factory_runtime",
            "--target=wasm32-unknown-unknown", "--crate-type=cdylib",
            "-Cpanic=abort", "-Coverflow-checks=yes", "-Ccodegen-units=1", "-Copt-level=s",
            "-Cstrip=symbols", "-Clink-arg=-zstack-size=65536",
            "-Clink-arg=--max-memory=262144", "-Clink-arg=--threads=1",
            "-o", "runtime.wasm",
        ], cwd, b"", 7)
        with open(Path(cwd, "runtime.wasm"), "rb") as module:
            wasm = module.read(262145)
        require(0 < len(wasm) <= 262144)
        digest = hashlib.sha256(wasm).hexdigest()
        require("expected_wasm_sha256" not in data or data["expected_wasm_sha256"] == digest)
        packet = {"wasm": base64.b64encode(wasm).decode("ascii"), "cases": cases}
        output = run([
            node, "--disable-wasm-trap-handler", "--max-old-space-size=32",
            "--wasm-max-mem-pages=4", "--wasm-max-code-space-size-mb=32", str(RUNNER)
        ], cwd, json.dumps(packet, ensure_ascii=False).encode("utf-8"), 2)
    scores = json.loads(output)
    require(isinstance(scores, list) and len(scores) == len(cases) and all(map(i32, scores)))
    return {"scores": scores, "wasm_sha256": digest}


if __name__ == "__main__":
    try:
        print(json.dumps(evaluate(), separators=(",", ":")))
    except (OSError, KeyError, TypeError, ValueError, RecursionError, subprocess.SubprocessError):
        # Never relay compiler diagnostics or partial scores.
        sys.exit(22)
