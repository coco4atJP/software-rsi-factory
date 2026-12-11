"""Product-specific feedback ports, with a constrained server-side input contract."""
import re
import tomllib

from .core import TOKEN

ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def load_manifest(path):
    with path.open("rb") as feed:
        raw = feed.read(65537)
    if len(raw) > 65536:
        raise ValueError("feedback manifest exceeds size limit")
    data = tomllib.loads(raw.decode())
    if set(data) != {"product", "ports"} or not isinstance(data["product"], str) or not TOKEN.fullmatch(data["product"]):
        raise ValueError("invalid product manifest")
    ports = data["ports"]
    if not isinstance(ports, dict) or not 1 <= len(ports) <= 24:
        raise ValueError("manifest must define 1–24 feedback ports")
    for name, port in ports.items():
        if not TOKEN.fullmatch(name) or not isinstance(port, dict) or set(port) != {"area", "label", "reasons"}:
            raise ValueError("invalid feedback port")
        if not isinstance(port["area"], str) or not TOKEN.fullmatch(port["area"]) or not label(port["label"]):
            raise ValueError("invalid feedback port area or label")
        reasons = port["reasons"]
        if not isinstance(reasons, dict) or not 1 <= len(reasons) <= 12:
            raise ValueError("feedback port must define 1–12 reasons")
        if any(not TOKEN.fullmatch(code) or not label(text) for code, text in reasons.items()):
            raise ValueError("invalid feedback reason")
    return data


def label(value):
    return isinstance(value, str) and 1 <= len(value) <= 64 and value.isprintable() and bool(value.strip())


def accept(db, manifest, payload):
    # This function is behind the product's own server and does not authenticate the user.
    # Only symbolic identifiers are retained; no account identifiers, free text or recordings.
    if (not isinstance(payload, dict) or set(payload) != {"id", "port", "reason"} or
            not all(isinstance(value, str) for value in payload.values()) or
            not ID.fullmatch(payload["id"])):
        raise ValueError("invalid feedback fields")
    port = manifest["ports"].get(payload["port"])
    if port is None or payload["reason"] not in port["reasons"]:
        raise ValueError("feedback port or reason is not allowed")
    event_id = "feedback-" + payload["id"]
    row = (event_id, "human", port["area"], payload["reason"])
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS feedback_product (id INTEGER PRIMARY KEY CHECK(id=1), name TEXT NOT NULL)")
        db.execute("""CREATE TABLE IF NOT EXISTS feedback_receipts (
            event_id TEXT PRIMARY KEY, port TEXT NOT NULL, at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        product = db.execute("SELECT name FROM feedback_product WHERE id=1").fetchone()
        if product is None:
            db.execute("INSERT INTO feedback_product VALUES (1, ?)", (manifest["product"],))
        elif product[0] != manifest["product"]:
            raise ValueError("database belongs to another product")
        added = db.execute("INSERT OR IGNORE INTO events VALUES (?,?,?,?)", row).rowcount
        if added:
            db.execute("INSERT INTO feedback_receipts(event_id,port) VALUES (?,?)", (event_id, payload["port"]))
        elif (db.execute("SELECT * FROM events WHERE event_id=?", (event_id,)).fetchone() != row or
              db.execute("SELECT port FROM feedback_receipts WHERE event_id=?", (event_id,)).fetchone()
              != (payload["port"],)):
            raise ValueError("feedback ID is already in use")
    return {"accepted": True, "duplicate": not bool(added)}
