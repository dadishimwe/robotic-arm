"""PCA9685 access and per-channel run/stop state."""
import threading
import time

from config import (
    CHANNELS,
    HEARTBEAT_TIMEOUT,
    MIN_US,
    MAX_US,
    PCA_ADDRESS,
    SLEW_SCALES,
    angle_to_us,
    channel_mode,
    clamp_angle,
    clamp_drive_pulse,
    effective_direction,
    save_config,
)

lock = threading.RLock()
running = {ch: None for ch in CHANNELS}
latched = {ch: False for ch in CHANNELS}
last_beat = {ch: 0.0 for ch in CHANNELS}
was_connected = False
armed = False
last_auto_estop_reason = None
last_operator_activity = time.monotonic()
last_idle_disarm_reason = None

pca = None
cfg = None
hardware = {
    "connected": False,
    "address": f"0x{PCA_ADDRESS:02x}",
    "error": "Hardware not initialized yet",
    "lost": False,
}


def set_config(config):
    global cfg
    cfg = config


def hardware_payload():
    return {
        "connected": hardware["connected"],
        "address": hardware["address"],
        "error": hardware["error"],
        "demo_mode": not hardware["connected"],
        "lost": bool(hardware.get("lost")),
    }


def set_hardware_status(connected, error=None):
    global was_connected
    hardware["connected"] = bool(connected)
    hardware["address"] = f"0x{PCA_ADDRESS:02x}"
    hardware["error"] = None if connected else (error or "PCA9685 not found")
    if connected:
        hardware["lost"] = False
        was_connected = True
    elif was_connected:
        hardware["lost"] = True


def is_armed():
    return bool(armed)


def touch_activity():
    """Mark operator activity (resets idle-disarm timer)."""
    global last_operator_activity
    last_operator_activity = time.monotonic()


def set_armed(value, stop_motion=True):
    """Arming gate: off by default. Disarm stops motion and cuts PWM."""
    global armed
    armed = bool(value)
    touch_activity()
    if not armed and stop_motion:
        stop_all(force_cut=True)
    return armed


def require_armed():
    if not armed:
        raise PermissionError("not armed")


def idle_disarm_minutes():
    try:
        return max(1, min(240, int((cfg or {}).get("ui", {}).get("idle_disarm_min", 10))))
    except (TypeError, ValueError):
        return 10


def maybe_idle_disarm(now=None):
    """If ARMED and idle too long, cut PWM and disarm. Caller should hold lock."""
    global last_idle_disarm_reason
    if not armed:
        return False
    now = time.monotonic() if now is None else now
    limit_s = idle_disarm_minutes() * 60.0
    if now - last_operator_activity < limit_s:
        return False
    last_idle_disarm_reason = f"idle>{idle_disarm_minutes()}m"
    set_armed(False, stop_motion=True)
    try:
        import session_log

        session_log.log("idle_disarm", minutes=idle_disarm_minutes())
    except Exception:
        pass
    return True


def auto_estop(reason="pca_lost"):
    """Cut all motion, disarm, record reason. Caller should hold lock."""
    global last_auto_estop_reason
    last_auto_estop_reason = str(reason)[:80]
    set_armed(False, stop_motion=True)
    try:
        import session_log

        session_log.log("auto_estop", reason=last_auto_estop_reason)
    except Exception:
        pass
    return last_auto_estop_reason


def init_hardware():
    """Try to open the PCA9685. On failure, keep running in UI-only mode."""
    global pca
    with lock:
        if pca is not None:
            try:
                pca.deinit()
            except Exception:
                pass
            pca = None

    try:
        import board
        import busio
        from adafruit_pca9685 import PCA9685

        i2c = busio.I2C(board.SCL, board.SDA)
        device = PCA9685(i2c, address=PCA_ADDRESS)
        device.frequency = 50
        with lock:
            pca = device
            set_hardware_status(True)
        return True
    except Exception as exc:
        with lock:
            pca = None
            set_hardware_status(False, str(exc))
        return False


def probe_still_connected():
    """Best-effort mid-session check used by the status poller."""
    global pca
    if pca is None:
        if was_connected:
            set_hardware_status(False, hardware.get("error") or "PCA9685 connection lost")
            if armed:
                auto_estop("pca_lost")
        return False
    try:
        # Reading mode register is enough to detect a bus drop on many boards.
        _ = pca.channels[0].duty_cycle
        return True
    except Exception as exc:
        with lock:
            try:
                pca.deinit()
            except Exception:
                pass
            pca = None
            set_hardware_status(False, f"PCA9685 connection lost: {exc}")
            if armed:
                auto_estop("pca_lost")
        return False


def set_us(ch, us):
    """Drive a channel if hardware is present. Safe no-op otherwise."""
    if pca is None:
        return
    us = max(MIN_US, min(MAX_US, int(us)))
    try:
        pca.channels[ch].duty_cycle = int((us / 20000) * 65535)
    except Exception as exc:
        set_hardware_status(False, f"PCA9685 write failed: {exc}")


def cut_channel(ch):
    if pca is None:
        return
    try:
        pca.channels[ch].duty_cycle = 0
    except Exception as exc:
        set_hardware_status(False, f"PCA9685 write failed: {exc}")


def _slew_scale():
    name = str((cfg.get("ui") or {}).get("slew") or "norm").lower()
    return SLEW_SCALES.get(name, 1.0)


def drive_pulse(ch, pulse_key):
    """Apply a named pulse with soft speed limiting and slew tier."""
    ch_cfg = cfg["channels"][str(ch)]
    raw = int(ch_cfg[pulse_key])
    if pulse_key in ("back", "forth") and channel_mode(ch_cfg) != "positional":
        stop = int(ch_cfg.get("stop", 1500))
        scale = _slew_scale()
        delta = int(round((raw - stop) * scale))
        raw = stop + delta
    set_us(ch, clamp_drive_pulse(cfg, ch, pulse_key, raw))


def drive_direction(ch, direction):
    pulse_key = effective_direction(cfg, ch, direction)
    drive_pulse(ch, pulse_key)


def set_angle(ch, angle, persist=True):
    """Drive a positional channel to an absolute angle (degrees)."""
    if ch not in CHANNELS:
        raise ValueError("bad channel")
    ch_cfg = cfg["channels"][str(ch)]
    if channel_mode(ch_cfg) != "positional":
        raise ValueError("channel is not positional")
    angle = clamp_angle(ch_cfg, angle)
    us = angle_to_us(ch_cfg, angle)
    ch_cfg["angle"] = angle
    set_us(ch, us)
    if persist:
        save_config(cfg)
    return angle, us


def nudge_angle(ch, delta, persist=True):
    """Nudge a positional channel by delta degrees."""
    ch_cfg = cfg["channels"][str(ch)]
    if channel_mode(ch_cfg) != "positional":
        raise ValueError("channel is not positional")
    current = int(ch_cfg.get("angle", 90))
    return set_angle(ch, current + int(delta), persist=persist)


def release(ch, force_cut=False):
    """Stop the servo. Call with the lock held.

    force_cut: always drop PWM (used for startup / E-STOP). A wrong Stop pulse
    otherwise keeps continuous-rotation servos spinning. Positional joints re-hold
    their last angle unless cut.
    """
    running[ch] = None
    latched[ch] = False
    ch_cfg = cfg["channels"][str(ch)]
    if force_cut or cfg["cut_signal"]:
        cut_channel(ch)
    elif channel_mode(ch_cfg) == "positional":
        set_us(ch, angle_to_us(ch_cfg, ch_cfg.get("angle", 90)))
    else:
        drive_pulse(ch, "stop")


def stop_all(force_cut=False):
    for ch in CHANNELS:
        release(ch, force_cut=force_cut)


def silence_all():
    """Cut PWM on every channel — safest idle after boot."""
    for ch in CHANNELS:
        release(ch, force_cut=True)


def run_channel(ch, direction, use_latch):
    ch_cfg = cfg["channels"][str(ch)]
    if channel_mode(ch_cfg) == "positional":
        raise ValueError("use /api/position for positional channels")
    running[ch] = direction
    latched[ch] = use_latch
    last_beat[ch] = time.monotonic()
    drive_direction(ch, direction)


def self_test(dwell_s=0.25):
    """Brief twitch each continuous joint; nudge positional ±step."""
    results = []
    if pca is None:
        return False, "No PCA9685 connected", results

    for ch in CHANNELS:
        ch_cfg = cfg["channels"][str(ch)]
        try:
            if channel_mode(ch_cfg) == "positional":
                step = int(ch_cfg.get("angle_step", 10))
                with lock:
                    nudge_angle(ch, step, persist=False)
                time.sleep(dwell_s)
                with lock:
                    nudge_angle(ch, -step, persist=True)
                time.sleep(dwell_s)
            else:
                with lock:
                    run_channel(ch, "forth", True)
                time.sleep(dwell_s)
                with lock:
                    run_channel(ch, "back", True)
                time.sleep(dwell_s)
                with lock:
                    release(ch)
        except Exception as exc:
            results.append({"ch": ch, "ok": False, "error": str(exc)})
            return False, str(exc), results
        results.append({"ch": ch, "ok": hardware["connected"]})
        if not hardware["connected"]:
            return False, hardware["error"], results
        time.sleep(0.1)

    return True, None, results


def motion_snapshot():
    any_latched = any(latched[ch] for ch in CHANNELS)
    any_running = any(running[ch] for ch in CHANNELS)
    idle_min = idle_disarm_minutes()
    idle_left = None
    if armed:
        elapsed = time.monotonic() - last_operator_activity
        idle_left = max(0, int(idle_min * 60 - elapsed))
    return {
        "running": {str(ch): running[ch] for ch in CHANNELS},
        "latched": {str(ch): latched[ch] for ch in CHANNELS},
        "any_latched": any_latched,
        "any_running": any_running,
        "armed": bool(armed),
        "auto_estop_reason": last_auto_estop_reason,
        "idle_disarm_reason": last_idle_disarm_reason,
        "idle_disarm_min": idle_min,
        "idle_disarm_in_s": idle_left,
    }


def shutdown():
    with lock:
        silence_all()
        if pca is not None:
            try:
                pca.deinit()
            except Exception:
                pass


def watchdog():
    while True:
        time.sleep(0.1)
        now = time.monotonic()
        with lock:
            for ch in CHANNELS:
                if running[ch] and not latched[ch] and now - last_beat[ch] > HEARTBEAT_TIMEOUT:
                    release(ch)
            maybe_idle_disarm(now)


def start_watchdog():
    threading.Thread(target=watchdog, daemon=True).start()
