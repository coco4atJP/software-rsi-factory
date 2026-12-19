#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
bin=${1:?pass the built Factory binary}
worker=${2:-"$root/workers/basket_solver.py"}
temp=$(mktemp -d)
pid=
cleanup() {
    if [[ -n "$pid" ]]; then
        kill "$pid" 2>/dev/null || true
        wait "$pid" 2>/dev/null || true
    fi
    rm -rf -- "$temp"
}
trap cleanup EXIT
cmd=("$bin" --db "$temp/pilot.db")
# Separate invocations even when using one implementation for both roles.
args=(pilot-serve --reproducer "$worker"
      --proposer "$worker" --staging-dir "$temp/staging"
      --window-seconds 2 --poll-seconds 1)
"${cmd[@]}" "${args[@]}" > "$temp/log" 2>&1 &
pid=$!
await_state() {
    local state=$1
    for _ in {1..120}; do
        if grep -Fq "\"state\":\"$state\"" "$temp/log"; then return; fi
        if ! kill -0 "$pid" 2>/dev/null; then break; fi
        sleep 0.1
    done
    cat "$temp/log" >&2
    return 1
}
await_state waiting-for-report
"${cmd[@]}" pilot-report >/dev/null
await_state staged
kill -KILL "$pid"
wait "$pid" 2>/dev/null || true
pid=
"${cmd[@]}" "${args[@]}" --once > "$temp/restart.json"
python3 - "$temp" <<'PY'
import hashlib
import json
import pathlib
import sys

root = pathlib.Path(sys.argv[1])
status = json.loads((root / "restart.json").read_text())
release, = (root / "staging").glob("*.json")
data = json.loads(release.read_text())
assert status["state"] == "staged"
assert status["production"]["state"] == "awaiting-human"
assert not status["new_staging_file"]
assert release.stem == data["revision"] == status["revision"]
assert hashlib.sha256(data["rule"].encode()).hexdigest() == status["sha256"]
print("Pilot smoke: unattended staging, exact bytes, SIGKILL restart, production pending")
PY
