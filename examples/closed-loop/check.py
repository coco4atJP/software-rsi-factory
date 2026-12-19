#!/usr/bin/env python3
"""An operator-owned acceptance test run on the exact exported product files."""
import json
from pathlib import Path
import sys

from notes import Editor


json.load(sys.stdin)
config = json.loads(Path("storage.json").read_text())
disk = {}
Editor(config, disk).save("work", "report")
if Editor(config, disk).open("work") != "report":
    print(json.dumps({"code": "draft-lost"}))
    sys.exit(1)
