"""A tiny offline notes app. State outside the tab survives reopening it."""
import json
from pathlib import Path


class Editor:
    def __init__(self, config, disk):
        self.config = config
        self.drafts = disk if config["persist"] else {}

    def key(self, note):
        return note if self.config["per_note"] else "shared"

    def save(self, note, text):
        self.drafts[self.key(note)] = text

    def open(self, note):
        return self.drafts.get(self.key(note))


if __name__ == "__main__":
    settings = json.loads(Path(__file__).with_name("storage.json").read_text())
    disk = {}
    tab = Editor(settings, disk)
    tab.save("a", "tea")
    tab.save("b", "coffee")
    reopened = Editor(settings, disk)
    print(json.dumps({note: reopened.open(note) for note in ("a", "b")}))
