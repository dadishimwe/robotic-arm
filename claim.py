"""Single-operator claim so two browsers cannot drive the arm at once."""
import secrets
import threading
import time

from config import CLAIM_TIMEOUT

_lock = threading.Lock()
_claim_id = None
_claim_name = None
_claim_expires = 0.0


def payload():
    now = time.monotonic()
    with _lock:
        active = bool(_claim_id and now <= _claim_expires)
        return {
            "active": active,
            "owner": _claim_name if active else None,
            "expires_in": max(0.0, round(_claim_expires - now, 1)) if active else 0.0,
        }


def _expired_locked(now):
    global _claim_id, _claim_name, _claim_expires
    if _claim_id and now > _claim_expires:
        _claim_id = None
        _claim_name = None
        _claim_expires = 0.0


def acquire(name="Operator"):
    global _claim_id, _claim_name, _claim_expires
    now = time.monotonic()
    with _lock:
        _expired_locked(now)
        if _claim_id:
            return None, payload()
        _claim_id = secrets.token_urlsafe(12)
        _claim_name = (str(name).strip() or "Operator")[:40]
        _claim_expires = now + CLAIM_TIMEOUT
        return _claim_id, payload()


def refresh(claim_id):
    global _claim_expires
    now = time.monotonic()
    with _lock:
        _expired_locked(now)
        if not _claim_id or not claim_id or not secrets.compare_digest(claim_id, _claim_id):
            return False, payload()
        _claim_expires = now + CLAIM_TIMEOUT
        return True, payload()


def release(claim_id):
    global _claim_id, _claim_name, _claim_expires
    with _lock:
        if _claim_id and claim_id and secrets.compare_digest(claim_id, _claim_id):
            _claim_id = None
            _claim_name = None
            _claim_expires = 0.0
            return True, payload()
        _expired_locked(time.monotonic())
        return False, payload()


def force_release():
    global _claim_id, _claim_name, _claim_expires
    with _lock:
        _claim_id = None
        _claim_name = None
        _claim_expires = 0.0
        return payload()


def owns(claim_id):
    now = time.monotonic()
    with _lock:
        _expired_locked(now)
        return bool(_claim_id and claim_id and secrets.compare_digest(claim_id, _claim_id))
