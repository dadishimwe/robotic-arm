"""
Optional joint feedback: GPIO limit switches now, encoder hooks later.

Limit switches (when enabled) force-stop a channel while the input is active.
Encoders are not wired yet — status exposes the placeholder so the UI can show it.
"""
import threading
import time

from config import CHANNELS

_lock = threading.Lock()
_stop = threading.Event()
_thread = None
_cfg = None
_gpio = None
_pins = {}
_triggered = {ch: False for ch in CHANNELS}
_error = None


def set_config(cfg):
    global _cfg
    _cfg = cfg


def status_payload():
    with _lock:
        return {
            "limits": {
                "enabled": bool((_cfg or {}).get("limits", {}).get("enabled")),
                "available": _gpio is not None and _error is None,
                "error": _error,
                "triggered": {str(ch): _triggered[ch] for ch in CHANNELS},
                "pins": dict((_cfg or {}).get("limits", {}).get("pins") or {}),
            },
            "encoders": dict((_cfg or {}).get("encoders") or {}),
        }


def _load_gpio():
    global _gpio, _error
    try:
        import RPi.GPIO as GPIO

        _gpio = GPIO
        _error = None
        return True
    except Exception as exc:
        _gpio = None
        _error = f"GPIO unavailable: {exc}"
        return False


def reconfigure():
    """Apply limit-switch pins from config. Safe to call often."""
    global _pins, _error
    if _cfg is None:
        return
    limits = _cfg.get("limits") or {}
    if not limits.get("enabled"):
        _cleanup_pins()
        with _lock:
            for ch in CHANNELS:
                _triggered[ch] = False
        return

    if _gpio is None and not _load_gpio():
        return

    active_high = bool(limits.get("active_high"))
    new_pins = {}
    try:
        _gpio.setmode(_gpio.BCM)
        _gpio.setwarnings(False)
        for ch in CHANNELS:
            raw = (limits.get("pins") or {}).get(str(ch))
            if raw in (None, "", False):
                continue
            pin = int(raw)
            pull = _gpio.PUD_DOWN if active_high else _gpio.PUD_UP
            _gpio.setup(pin, _gpio.IN, pull_up_down=pull)
            new_pins[ch] = pin
        # Drop pins no longer used
        for ch, pin in list(_pins.items()):
            if ch not in new_pins:
                try:
                    _gpio.cleanup(pin)
                except Exception:
                    pass
        _pins = new_pins
        _error = None
    except Exception as exc:
        _error = str(exc)


def _cleanup_pins():
    global _pins
    if _gpio is None:
        _pins = {}
        return
    for pin in _pins.values():
        try:
            _gpio.cleanup(pin)
        except Exception:
            pass
    _pins = {}


def _read_triggered(ch):
    pin = _pins.get(ch)
    if pin is None or _gpio is None or _cfg is None:
        return False
    active_high = bool(_cfg.get("limits", {}).get("active_high"))
    level = _gpio.input(pin)
    return bool(level) if active_high else not bool(level)


def _loop(on_trigger):
    while not _stop.is_set():
        if _cfg and _cfg.get("limits", {}).get("enabled") and _pins:
            hit = []
            with _lock:
                for ch in list(_pins.keys()):
                    active = _read_triggered(ch)
                    _triggered[ch] = active
                    if active:
                        hit.append(ch)
            for ch in hit:
                try:
                    on_trigger(ch)
                except Exception:
                    pass
        else:
            with _lock:
                for ch in CHANNELS:
                    _triggered[ch] = False
        time.sleep(0.05)


def start(on_trigger):
    global _thread
    reconfigure()
    if _thread and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, args=(on_trigger,), daemon=True)
    _thread.start()


def shutdown():
    _stop.set()
    _cleanup_pins()
