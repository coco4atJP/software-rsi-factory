"""Bounded, tool-free HTTP JSON transport for Factory workers."""
import ipaddress
import json
import os
from pathlib import Path
import stat
import sys
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

def read_bounded(stream, ceiling):
    value = stream.read(ceiling + 1)
    if len(value) > ceiling:
        raise ValueError("input exceeds bound")
    return value


def object_unique(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate key")
        obj[key] = value
    return obj


def decode(data):
    return json.loads(data, object_pairs_hook=object_unique)


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        raise ValueError("unexpected redirect")


def config():
    path = Path(os.environ["FACTORY_MODEL_CONFIG"])
    with path.open("rb") as f:
        obj = decode(read_bounded(f, 8192))
    if (not isinstance(obj, dict)
            or not {"url", "model"} <= set(obj)
            or not set(obj) <= {"url", "model", "key_file", "provider", "auth"}):
        raise ValueError("invalid configuration keys")
    url, model = obj["url"], obj["model"]
    if "provider" in obj and obj["provider"] not in ("liquid", "gemini"):
        raise ValueError("invalid provider")
    auth = obj.get("auth", "bearer")
    if auth not in ("bearer", "x-goog-api-key"):
        raise ValueError("invalid authentication mode")
    if (not isinstance(url, str) or len(url) > 2048
            or any(ord(c) <= 32 or ord(c) >= 127 for c in url)
            or not isinstance(model, str) or not 0 < len(model) <= 256
            or any(ord(c) < 32 for c in model)):
        raise ValueError("invalid endpoint or model")
    parsed = urlsplit(url)
    if (not parsed.hostname or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment
            or not parsed.path.endswith(("/chat/completions", "/systemone", "/decisions"))
            or parsed.port == 0):
        raise ValueError("invalid endpoint")
    if parsed.scheme == "http":
        if not ipaddress.ip_address(parsed.hostname).is_loopback:
            raise ValueError("cleartext is only allowed on loopback")
    elif parsed.scheme != "https":
        raise ValueError("unsupported endpoint scheme")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if "key_file" in obj:
        key_path = Path(obj["key_file"])
        if not key_path.is_absolute():
            key_path = path.parent / key_path
        with os.fdopen(os.open(key_path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as f:
            mode = os.fstat(f.fileno()).st_mode
            if not stat.S_ISREG(mode) or mode & 0o077:
                raise ValueError("credential must be a private regular file")
            key = read_bounded(f, 4096).strip().decode("ascii")
        if not key or any(ord(c) < 33 or ord(c) > 126 for c in key):
            raise ValueError("invalid credential")
        if auth == "x-goog-api-key":
            headers["x-goog-api-key"] = key
        else:
            headers["Authorization"] = "Bearer " + key
    return url, headers, model, obj.get("provider")


def fetch_json(url, headers, payload, timeout):
    request = Request(url, json.dumps(payload).encode(), headers=headers)
    with build_opener(ProxyHandler({}), NoRedirects()).open(request, timeout=timeout) as response:
        return read_bounded(response, 32768)


# Existing chat-completion workers import the historical name.
fetch_completion = fetch_json


def plain_completion(raw):
    (choice,) = decode(raw)["choices"]
    message = choice["message"]
    if (choice.get("finish_reason") != "stop" or message.get("tool_calls")
            or message.get("function_call") or message.get("refusal")):
        raise ValueError("completion was not a plain text proposal")
    return message["content"]
