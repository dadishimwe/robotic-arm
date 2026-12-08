"""PCA9685 access and per-channel run/stop state."""
import threading
import time

from config import (
    CHANNELS,
    HEARTBEAT_TIMEOUT,
    MIN_US,
    MAX_US,
    PCA_ADDRESS,
    clamp_drive_pulse,
    effective_direction,
)

lock = threading.Lock()
running = {ch: None for ch in CHANNELS}
latched = {ch: False for ch in CHANNELS}
last_beat = {ch: 0.0 for ch in CHANNELS}
was_connected = False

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


def drive_pulse(ch, pulse_key):
    """Apply a named pulse with soft speed limiting."""
    raw = cfg["channels"][str(ch)][pulse_key]
    set_us(ch, clamp_drive_pulse(cfg, ch, pulse_key, raw))


def drive_direction(ch, direction):
    pulse_key = effective_direction(cfg, ch, direction)
    drive_pulse(ch, pulse_key)


def release(ch, force_cut=False):
    """Stop the servo. Call with the lock held.

    force_cut: always drop PWM (used for startup / E-STOP). A wrong Stop pulse
    otherwise keeps continuous-rotation servos spinning.
    """
    running[ch] = None
    latched[ch] = False
    if force_cut or cfg["cut_signal"]:
        cut_channel(ch)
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
    running[ch] = direction
    latched[ch] = use_latch
    last_beat[ch] = time.monotonic()
    drive_direction(ch, direction)


def self_test(dwell_s=0.25):
    """Brief twitch each joint. Caller must hold claim; runs outside lock between moves."""
    results = []
    if pca is None:
        return False, "No PCA9685 connected", results

    for ch in CHANNELS:
        with lock:
            run_channel(ch, "forth", True)
        time.sleep(dwell_s)
        with lock:
            run_channel(ch, "back", True)
        time.sleep(dwell_s)
        with lock:
            release(ch)
        results.append({"ch": ch, "ok": hardware["connected"]})
        if not hardware["connected"]:
            return False, hardware["error"], results
        time.sleep(0.1)

    return True, None, results


def motion_snapshot():
    any_latched = any(latched[ch] for ch in CHANNELS)
    any_running = any(running[ch] for ch in CHANNELS)
    return {
        "running": {str(ch): running[ch] for ch in CHANNELS},
        "latched": {str(ch): latched[ch] for ch in CHANNELS},
        "any_latched": any_latched,
        "any_running": any_running,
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


def start_watchdog():
    threading.Thread(target=watchdog, daemon=True).start()
