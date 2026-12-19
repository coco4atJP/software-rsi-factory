#!/usr/bin/env python3
"""A regression review independent of the single-note acceptance test."""
import json
import sys

from notes import Editor


patch = json.load(sys.stdin)["patch"]
(line,) = [s[1:] for s in patch.splitlines() if s.startswith("+{")]
config = json.loads(line)
disk = {}
tab = Editor(config, disk)
tab.save("work", "report")
tab.save("private", "letter")
reopened = Editor(config, disk)
if reopened.open("work") == "report" and reopened.open("private") == "letter":
    print(json.dumps({"approved": True}))
else:
    print(json.dumps({"approved": False, "reason": "draft-overwrite"}))
