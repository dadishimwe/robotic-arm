"""Joint map, paths, and persisted servo settings."""
import json
import os
import secrets
import tempfile

# Default labels (overridable in saved config)
JOINTS = {
    0: "Base",
    1: "Shoulder",
    2: "Elbow",
    3: "Wrist",
    4: "Gripper",
}
CHANNELS = list(JOINTS.keys())

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE_DIR, "servo_config.json")
TOKEN_FILE = os.path.join(BASE_DIR, "servo_token.txt")
HEARTBEAT_TIMEOUT = 0.6
CLAIM_TIMEOUT = 8.0
MIN_US, MAX_US = 500, 2500
DEFAULT_MAX_OFFSET_US = 400
PCA_ADDRESS = 0x40


def _default_channels():
    # ~1500 µs is typical CR-servo neutral. A wrong "stop" (e.g. 1600) makes
    # the motor spin even when the UI thinks it is stopped.
    return {str(ch): {"back": 1400, "stop": 1500, "forth": 1600} for ch in CHANNELS}


def _default_presets(channels):
    return {
        "home": {"label": "Home", "channels": {k: dict(v) for k, v in channels.items()}},
        "reach": {"label": "Reach", "channels": {k: dict(v) for k, v in channels.items()}},
        "fold": {"label": "Fold", "channels": {k: dict(v) for k, v in channels.items()}},
    }


def _default_sequences():
    return {
        "demo": {
            "label": "Demo wave",
            "steps": [
                {"ch": 0, "dir": "forth", "ms": 800},
                {"ch": 0, "dir": "back", "ms": 800},
                {"action": "stop", "ch": 0},
                {"wait": 300},
                {"ch": 1, "dir": "forth", "ms": 600},
                {"ch": 1, "dir": "back", "ms": 600},
                {"action": "stop_all"},
            ],
        }
    }


def default_config():
    channels = _default_channels()
    return {
        # Safer default: no PWM when idle. Turn off after Stop is calibrated.
        "cut_signal": True,
        "max_offset_us": DEFAULT_MAX_OFFSET_US,
        "labels": {str(ch): JOINTS[ch] for ch in CHANNELS},
        "reversed": {str(ch): False for ch in CHANNELS},
        "channels": channels,
        "presets": _default_presets(channels),
        "sequences": _default_sequences(),
        "limits": {
            "enabled": False,
            "active_high": False,
            "pins": {str(ch): None for ch in CHANNELS},
        },
        "encoders": {
            "enabled": False,
            "note": "Hook quadrature/absolute encoders here later for true hold/soft-stop.",
        },
    }


def _clamp_pulse(val):
    return max(MIN_US, min(MAX_US, int(val)))


def merge_saved(saved):
    loaded = default_config()
    if not isinstance(saved, dict):
        return loaded

    loaded["cut_signal"] = bool(saved.get("cut_signal", False))
    if "max_offset_us" in saved:
        loaded["max_offset_us"] = max(20, min(1000, int(saved["max_offset_us"])))

    for ch in CHANNELS:
        key = str(ch)
        if key in (saved.get("labels") or {}):
            label = str(saved["labels"][key]).strip() or JOINTS[ch]
            loaded["labels"][key] = label[:32]
        if key in (saved.get("reversed") or {}):
            loaded["reversed"][key] = bool(saved["reversed"][key])
        ch_cfg = (saved.get("channels") or {}).get(key, {})
        for pulse_key in ("back", "stop", "forth"):
            if pulse_key in ch_cfg:
                loaded["channels"][key][pulse_key] = _clamp_pulse(ch_cfg[pulse_key])

    limits = saved.get("limits") or {}
    loaded["limits"]["enabled"] = bool(limits.get("enabled", False))
    loaded["limits"]["active_high"] = bool(limits.get("active_high", False))
    for ch in CHANNELS:
        pin = (limits.get("pins") or {}).get(str(ch))
        loaded["limits"]["pins"][str(ch)] = None if pin in (None, "", False) else int(pin)

    enc = saved.get("encoders") or {}
    loaded["encoders"]["enabled"] = bool(enc.get("enabled", False))
    if enc.get("note"):
        loaded["encoders"]["note"] = str(enc["note"])[:200]

    presets = saved.get("presets")
    if isinstance(presets, dict) and presets:
        loaded["presets"] = {}
        for name, preset in presets.items():
            if not isinstance(preset, dict):
                continue
            clean = {"label": str(preset.get("label") or name)[:40], "channels": {}}
            src = preset.get("channels") or {}
            for ch in CHANNELS:
                key = str(ch)
                base = dict(loaded["channels"][key])
                if key in src:
                    for pulse_key in ("back", "stop", "forth"):
                        if pulse_key in src[key]:
                            base[pulse_key] = _clamp_pulse(src[key][pulse_key])
                clean["channels"][key] = base
            loaded["presets"][str(name)[:40]] = clean

    sequences = saved.get("sequences")
    if isinstance(sequences, dict) and sequences:
        loaded["sequences"] = {}
        for name, seq in sequences.items():
            if not isinstance(seq, dict):
                continue
            steps = seq.get("steps") or []
            if not isinstance(steps, list):
                continue
            loaded["sequences"][str(name)[:40]] = {
                "label": str(seq.get("label") or name)[:40],
                "steps": steps[:100],
            }

    return loaded


def load_config():
    try:
        with open(CONFIG_FILE) as f:
            saved = json.load(f)
        return merge_saved(saved)
    except (FileNotFoundError, ValueError, TypeError, OSError):
        return default_config()


def save_config(cfg):
    """Atomically write config so a power cut mid-write cannot corrupt the file."""
    data = json.dumps(cfg, indent=2)
    fd, tmp_path = tempfile.mkstemp(dir=BASE_DIR, prefix=".servo_config.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, CONFIG_FILE)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def load_or_create_token():
    env = os.environ.get("SERVO_TOKEN", "").strip()
    if env:
        return env
    try:
        with open(TOKEN_FILE) as f:
            token = f.read().strip()
        if token:
            return token
    except FileNotFoundError:
        pass
    token = secrets.token_urlsafe(16)
    with open(TOKEN_FILE, "w") as f:
        f.write(token + "\n")
    try:
        os.chmod(TOKEN_FILE, 0o600)
    except OSError:
        pass
    return token


def effective_direction(cfg, ch, direction):
    """Map UI direction to stored pulse key, applying per-joint reverse."""
    if direction not in ("back", "forth"):
        raise ValueError("bad direction")
    if cfg["reversed"].get(str(ch)):
        return "forth" if direction == "back" else "back"
    return direction


def clamp_drive_pulse(cfg, ch, pulse_key, us):
    """Clamp a drive pulse to soft max offset from stop (stop itself unchanged)."""
    us = _clamp_pulse(us)
    if pulse_key == "stop":
        return us
    stop = cfg["channels"][str(ch)]["stop"]
    max_off = int(cfg.get("max_offset_us") or DEFAULT_MAX_OFFSET_US)
    return max(stop - max_off, min(stop + max_off, us))
