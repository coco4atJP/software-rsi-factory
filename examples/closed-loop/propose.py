#!/usr/bin/env python3
"""Two deterministic proposal workers, selected via the controller's role."""
import difflib
import json
import sys


request = json.load(sys.stdin)
issue = request["issue"]
before = request["files"]["storage.json"]
config = json.loads(before)
config["persist"] = True
if issue["persona"] == "storage":
    if issue["attempt"] > 1 and issue["previous"] not in ({"code": "draft-overwrite"}, {"code": "runtime-precheck"}):
        sys.exit(2)
    config["per_note"] = True
elif issue["persona"] != "frontend":
    sys.exit(2)
after = json.dumps(config) + "\n"
patch = difflib.unified_diff(
    before.splitlines(True), after.splitlines(True),
    fromfile="a/storage.json", tofile="b/storage.json",
)
print(json.dumps({"patch": "".join(patch)}))
