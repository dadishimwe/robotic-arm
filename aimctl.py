"""Shared short-burst aim (click-to-aim + motion track). Never latches the base."""
from __future__ import annotations

import threading

import hardware as hw
import session_log
from config import channel_mode

_aim_timers = []
_aim_lock = threading.Lock()


def cancel_aim_timers():
    with _aim_lock:
        timers = list(_aim_timers)
        _aim_timers.clear()
    for t in timers:
        try:
            t.cancel()
        except Exception:
            pass


def halt_base():
    """Cancel pending aim stops and release continuous base (ch0)."""
    cancel_aim_timers()
    with hw.lock:
        if channel_mode(hw.cfg["channels"]["0"]) == "continuous":
            hw.release(0)


def apply_aim_burst(
    dx,
    dy,
    *,
    deadzone,
    base_ms,
    shoulder_gain,
    base_ms_cap=400,
    require_targeting=False,
    log_event="aim",
    allow_base=True,
    allow_shoulder=True,
):
    """Apply normalized dx/dy (-1..1) as a timed base pulse + shoulder nudge.

    Caller should already have checked ARMED. Never latches. Returns moved dict
    or None if targeting gate blocks.
    """
    dx = max(-1.0, min(1.0, float(dx)))
    dy = max(-1.0, min(1.0, float(dy)))
    dead = float(deadzone)
    base_ms = int(base_ms)
    shoulder_gain = int(shoulder_gain)
    cap = int(base_ms_cap)

    with hw.lock:
        if not hw.is_armed():
            return None
        ui = hw.cfg.setdefault("ui", {})
        if require_targeting and not ui.get("targeting", True):
            return None

        hw.touch_activity()
        moved = {"base": None, "shoulder_delta": 0}

        if allow_base and abs(dx) >= dead:
            direction = "forth" if dx > 0 else "back"
            ms = max(40, min(cap, int(round(base_ms * abs(dx)))))
            if channel_mode(hw.cfg["channels"]["0"]) == "continuous":
                hw.run_channel(0, direction, False)

                def _stop_base(dir_snap=direction):
                    with hw.lock:
                        if hw.running[0] == dir_snap and not hw.latched[0]:
                            hw.release(0)

                t = threading.Timer(ms / 1000.0, _stop_base)
                t.daemon = True
                t.start()
                with _aim_lock:
                    _aim_timers.append(t)
                moved["base"] = direction
                moved["base_ms"] = ms

        if allow_shoulder and abs(dy) >= dead:
            delta = int(round(-dy * shoulder_gain))
            if delta:
                hw.nudge_angle(1, delta, persist=True)
                moved["shoulder_delta"] = delta

        session_log.log(
            log_event,
            dx=round(dx, 3),
            dy=round(dy, 3),
            base=moved.get("base"),
            shoulder_delta=moved.get("shoulder_delta", 0),
        )
        return moved
