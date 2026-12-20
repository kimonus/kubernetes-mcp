"""Stateless reverse pages over a bounded Kubernetes log window."""
import hashlib
import json
import re
import threading
from typing import Any

LOG_TOOLS = ("get_pod_logs", "get_previous_logs")
MAX_READ = 10 * 1024 * 1024
OVERLAP = 256
READ_SLOTS = threading.BoundedSemaphore(2)
OPTIONS: dict[str, dict[str, Any]] = {
    "tailLines": {"type": "integer", "minimum": 1, "maximum": 100000, "default": 200},
    "sinceSeconds": {"type": "integer", "minimum": 1, "maximum": 3600, "default": 3600},
    "continue": {"type": "string", "maxLength": 128},
}
STAMP = re.compile(rb"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?(?:Z|[+-]\d\d:\d\d)) ")


def options(args):
    opts = {}
    for key in ("tailLines", "sinceSeconds"):
        spec = OPTIONS[key]
        value = args.pop(key, spec["default"])
        if type(value) is not int or not 1 <= value <= spec["maximum"]:
            raise ValueError("Invalid log window")
        opts[key] = value
    cursor = None
    if "continue" in args:
        token = args.pop("continue")
        if not isinstance(token, str):
            raise ValueError("Invalid cursor")
        match = re.fullmatch(r"v1:([1-9][0-9]{0,7}):([a-f0-9]{16}):([a-f0-9]{64})", token)
        if not match:
            raise ValueError("Invalid cursor")
        cursor = int(match[1]), match[2], match[3]
    return opts, cursor


def timestamp(data, pos):
    match = STAMP.match(data, pos)
    return match[1].decode() if match else None


def page(data, scope, cursor, ident, budget, clipped=False):
    # Revalidate access and re-read on every call. This fingerprint detects
    # changes to the unread prefix, including shifts of the tail window.
    prefix = hashlib.sha256(json.dumps(scope, sort_keys=True).encode() + b"\0")

    def anchor(offset, size):
        return hashlib.sha256(data[offset:offset + min(64, size)]).hexdigest()[:16]

    def digest(size, offset=0):
        state = prefix.copy()
        state.update(memoryview(data)[offset:offset + size])
        return state.hexdigest()

    def locate(size, key, expected):
        # A wider tail on resume absorbs new writes. Locate the old window
        # without trusting timestamp uniqueness or retaining logs in memory.
        offset = 0
        for _ in range(OVERLAP + 1):
            if offset + size > len(data):
                break
            if anchor(offset, size) == key:
                # Bound hashing work even for adversarial repeated prefixes.
                return offset if digest(size, offset) == expected else None
            offset = data.find(b"\n", offset) + 1
            if not offset:
                break
        return None

    end = len(data)
    if cursor:
        offset = locate(*cursor)
        if offset is None:
            return {"available": False, "stale_cursor": True, "continue": None}
        end = cursor[0]
        if offset:
            data = data[offset:]

    last = data.rfind(b"\n", 0, max(0, end - 1)) + 1
    result: dict[str, Any] = {
        "available": True, "upstream_limit_bytes": MAX_READ + 1,
        "upstream_clipped": True if clipped else None,
        "last_timestamp": timestamp(data, last) if end else None,
        "ends_mid_line": bool(end and data[end - 1] != 10 and (end < len(data) or clipped)),
    }

    def render(start, token):
        first = data.rfind(b"\n", 0, start) + 1
        result.update({
            "untrusted_log_text": data[start:end].decode("utf-8", errors="replace"),
            "first_timestamp": timestamp(data, first) if end else None,
            "starts_mid_line": start != first,
            "continue": token,
            "truncated": True if start or clipped else None,
        })

    def fits(start):
        # Size both nested JSON encodings, including the actual request ID.
        render(start, f"v1:{start}:" + "0" * 81 if start else None)
        response = {"jsonrpc": "2.0", "id": ident, "result": {
            "content": [{"type": "text", "text": json.dumps(result)}]}}
        return len(json.dumps(response).encode()) <= budget

    start = max(0, end - budget)
    if not fits(start):
        low, high = start, end
        while low < high:
            mid = (low + high) // 2
            if fits(mid):
                high = mid
            else:
                low = mid + 1
        start = low
    # Prefer whole records. Fragment a single giant record only when needed.
    if start and data[start - 1] != 10:
        newline = data.find(b"\n", start, end - 1)
        if newline >= 0:
            start = newline + 1
        else:
            while start < end and data[start] & 0xC0 == 0x80:
                start += 1
    if (end and start == end) or not fits(start):
        raise ValueError("No space for log page")
    render(start, f"v1:{start}:{anchor(0, start)}:{digest(start)}" if start else None)
    return result
