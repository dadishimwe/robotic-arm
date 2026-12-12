"""Append-only session event log for the arm control panel."""
from __future__ import annotations

import json
import os
import threading
import time
from collections import deque

from config import BASE_DIR

LOG_FILE = os.path.join(BASE_DIR, "servo_session.jsonl")
MAX_RECENT = 50
MAX_FILE_BYTES = 2 * 1024 * 1024  # ~2 MB
TRIM_KEEP_LINES = 500
_lock = threading.Lock()
_recent = deque(maxlen=MAX_RECENT)
_ops_since_trim = 0


def _trim_file_if_needed_unlocked() -> None:
    """If the log grows past MAX_FILE_BYTES, keep the last TRIM_KEEP_LINES."""
    try:
        size = os.path.getsize(LOG_FILE)
    except OSError:
        return
    if size <= MAX_FILE_BYTES:
        return
    try:
        with open(LOG_FILE, "r", encoding="utf-8") as f:
            lines = f.readlines()
        keep = lines[-TRIM_KEEP_LINES:]
        tmp = LOG_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.writelines(keep)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, LOG_FILE)
    except OSError:
        try:
            os.unlink(LOG_FILE + ".tmp")
        except OSError:
            pass


def _append(event: dict) -> None:
    global _ops_since_trim
    line = json.dumps(event, separators=(",", ":"))
    with _lock:
        _recent.append(event)
        try:
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(line + "\n")
            _ops_since_trim += 1
            # Check size every ~25 writes to avoid stat storm.
            if _ops_since_trim >= 25:
                _ops_since_trim = 0
                _trim_file_if_needed_unlocked()
        except OSError:
            pass


def log(kind: str, **fields) -> None:
    event = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "kind": str(kind)[:64],
    }
    for key, val in fields.items():
        if val is None:
            continue
        if isinstance(val, (str, int, float, bool)):
            event[key] = val
        else:
            event[key] = str(val)[:200]
    _append(event)


def recent(limit: int = 50) -> list:
    n = max(1, min(200, int(limit)))
    with _lock:
        items = list(_recent)[-n:]
    if items:
        return items
    # Cold start: tail the file once.
    try:
        with open(LOG_FILE, "r", encoding="utf-8") as f:
            lines = f.readlines()[-n:]
        out = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        with _lock:
            _recent.clear()
            _recent.extend(out[-MAX_RECENT:])
        return out
    except OSError:
        return []
