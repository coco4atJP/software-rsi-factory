#!/usr/bin/env python3
"""Check a new editor session against the integration branch or a replay input."""
import json
from pathlib import Path
import subprocess
import sys

from notes import Editor


request = json.load(sys.stdin)
case = request["case"]
if case is None:
    repo = Path(__file__).parent / "product"
    raw = subprocess.check_output(
        ["git", "-C", repo, "show", "refs/heads/factory/integration:storage.json"],
        timeout=3,
    )
    config = json.loads(raw)
else:
    # Replay passes only a case ID. The desired verdict lives in the monitor.
    config = json.loads((Path(__file__).parent / "cases.json").read_text())[case]

disk = {}
tab = Editor(config, disk)
if request["probe"] == "new":
    finding = tab.open("empty") is not None
elif request["probe"] in ("reload", "read"):
    tab.save("draft", "offline draft")
    if request["probe"] == "reload":
        tab = Editor(config, disk)
    finding = tab.open("draft") != "offline draft"
else:
    sys.exit(2)
print(json.dumps({"finding": finding}))
