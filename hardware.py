"""PCA9685 access and per-channel run/stop state."""
import threading
import time

from config import CHANNELS, HEARTBEAT_TIMEOUT, MIN_US, MAX_US, PCA_ADDRESS

lock = threading.Lock()
running = {ch: None for ch in CHANNELS}
latched = {ch: False for ch in CHANNELS}
last_beat = {ch: 0.0 for ch in CHANNELS}

pca = None
cfg = None
hardware = {
    "connected": False,
    "address": f"0x{PCA_ADDRESS:02x}",
    "error": "Hardware not initialized yet",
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
    }


def set_hardware_status(connected, error=None):
    hardware["connected"] = bool(connected)
    hardware["address"] = f"0x{PCA_ADDRESS:02x}"
    hardware["error"] = None if connected else (error or "PCA9685 not found")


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


def set_us(ch, us):
    """Drive a channel if hardware is present. Safe no-op otherwise."""
    if pca is None:
        return
    us = max(MIN_US, min(MAX_US, int(us)))
    pca.channels[ch].duty_cycle = int((us / 20000) * 65535)


def cut_channel(ch):
    if pca is None:
        return
    pca.channels[ch].duty_cycle = 0


def release(ch):
    """Stop the servo. Call with the lock held."""
    running[ch] = None
    latched[ch] = False
    if cfg["cut_signal"]:
        cut_channel(ch)
    else:
        set_us(ch, cfg["channels"][str(ch)]["stop"])


def shutdown():
    with lock:
        for ch in CHANNELS:
            running[ch] = None
            latched[ch] = False
            cut_channel(ch)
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
