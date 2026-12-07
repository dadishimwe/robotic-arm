"""Background timed motion sequences."""
import threading
import time

from config import CHANNELS, effective_direction

_lock = threading.Lock()
_stop = threading.Event()
_thread = None
_state = {
    "running": False,
    "name": None,
    "label": None,
    "step_index": -1,
    "error": None,
}


def status_payload():
    with _lock:
        return dict(_state)


def stop():
    _stop.set()
    thread = _thread
    if thread and thread.is_alive() and thread is not threading.current_thread():
        thread.join(timeout=2.0)
    with _lock:
        _state.update(running=False, name=None, label=None, step_index=-1)


def _set(**kwargs):
    with _lock:
        _state.update(kwargs)


def _run_step(hw, step):
    if "wait" in step:
        ms = max(0, int(step["wait"]))
        end = time.monotonic() + ms / 1000.0
        while time.monotonic() < end:
            if _stop.is_set():
                return
            time.sleep(0.05)
        return

    action = step.get("action")
    if action == "stop_all":
        with hw.lock:
            for ch in CHANNELS:
                hw.release(ch)
        return

    if action == "stop":
        ch = int(step["ch"])
        if ch not in CHANNELS:
            raise ValueError("bad channel")
        with hw.lock:
            hw.release(ch)
        return

    ch = int(step["ch"])
    direction = step["dir"]
    ms = max(0, int(step.get("ms", 500)))
    if ch not in CHANNELS or direction not in ("back", "forth"):
        raise ValueError("bad step")

    with hw.lock:
        pulse_key = effective_direction(hw.cfg, ch, direction)
        hw.running[ch] = direction
        hw.latched[ch] = True
        hw.last_beat[ch] = time.monotonic()
        hw.drive_pulse(ch, pulse_key)

    end = time.monotonic() + ms / 1000.0
    while time.monotonic() < end:
        if _stop.is_set():
            return
        time.sleep(0.05)

    with hw.lock:
        hw.release(ch)


def _worker(hw, name, seq):
    try:
        steps = seq.get("steps") or []
        for idx, step in enumerate(steps):
            if _stop.is_set():
                break
            _set(step_index=idx)
            _run_step(hw, step)
        _set(error=None)
    except Exception as exc:
        _set(error=str(exc))
    finally:
        with hw.lock:
            for ch in CHANNELS:
                hw.release(ch)
        _set(running=False, name=None, label=None, step_index=-1)


def start(hw, name):
    global _thread
    stop()
    seq = (hw.cfg.get("sequences") or {}).get(name)
    if not seq:
        raise ValueError("unknown sequence")
    _stop.clear()
    _set(running=True, name=name, label=seq.get("label") or name, step_index=0, error=None)
    _thread = threading.Thread(target=_worker, args=(hw, name, seq), daemon=True)
    _thread.start()
    return status_payload()
