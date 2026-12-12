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
# UI focuses on these two for the targeting dashboard (others stay in config).
ACTIVE_CHANNELS = [0, 1]

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE_DIR, "servo_config.json")
TOKEN_FILE = os.path.join(BASE_DIR, "servo_token.txt")
HEARTBEAT_TIMEOUT = 0.6
CLAIM_TIMEOUT = 8.0
MIN_US, MAX_US = 500, 2500
DEFAULT_MAX_OFFSET_US = 400
PCA_ADDRESS = 0x40


def _continuous_channel():
    return {
        "mode": "continuous",
        "back": 1400,
        "stop": 1500,
        "forth": 1600,
    }


def _positional_channel():
    # MG90S-friendly defaults: wide travel, 90° at center.
    return {
        "mode": "positional",
        "min_us": 1000,
        "center_us": 1500,
        "max_us": 2000,
        "angle_min": 0,
        "angle_max": 180,
        "angle": 90,
        "angle_step": 10,
        # Keep CR keys for preset merge compatibility / unused.
        "back": 1400,
        "stop": 1500,
        "forth": 1600,
    }


def _default_channels():
    chans = {}
    for ch in CHANNELS:
        if ch == 1:
            chans[str(ch)] = _positional_channel()
        else:
            chans[str(ch)] = _continuous_channel()
    return chans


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
                {"ch": 1, "delta": 10},
                {"ch": 1, "delta": -10},
                {"action": "stop_all"},
            ],
        }
    }


def default_config():
    channels = _default_channels()
    return {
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
        "ui": {
            "active_channels": list(ACTIVE_CHANNELS),
            "targeting": True,
        },
    }


def _clamp_pulse(val):
    return max(MIN_US, min(MAX_US, int(val)))


def channel_mode(ch_cfg):
    mode = str((ch_cfg or {}).get("mode") or "continuous").lower()
    return "positional" if mode == "positional" else "continuous"


def angle_to_us(ch_cfg, angle):
    """Linear map angle_min..angle_max → min_us..max_us."""
    a_min = float(ch_cfg.get("angle_min", 0))
    a_max = float(ch_cfg.get("angle_max", 180))
    u_min = float(ch_cfg.get("min_us", 1000))
    u_max = float(ch_cfg.get("max_us", 2000))
    if a_max == a_min:
        return _clamp_pulse(int(round((u_min + u_max) / 2)))
    t = (float(angle) - a_min) / (a_max - a_min)
    t = max(0.0, min(1.0, t))
    return _clamp_pulse(int(round(u_min + t * (u_max - u_min))))


def us_to_angle(ch_cfg, us):
    a_min = float(ch_cfg.get("angle_min", 0))
    a_max = float(ch_cfg.get("angle_max", 180))
    u_min = float(ch_cfg.get("min_us", 1000))
    u_max = float(ch_cfg.get("max_us", 2000))
    if u_max == u_min:
        return int(round((a_min + a_max) / 2))
    t = (float(us) - u_min) / (u_max - u_min)
    t = max(0.0, min(1.0, t))
    return int(round(a_min + t * (a_max - a_min)))


def clamp_angle(ch_cfg, angle):
    a_min = int(ch_cfg.get("angle_min", 0))
    a_max = int(ch_cfg.get("angle_max", 180))
    return max(a_min, min(a_max, int(round(angle))))


def _merge_channel(base, saved_ch):
    out = dict(base)
    if not isinstance(saved_ch, dict):
        return out
    if "mode" in saved_ch:
        out["mode"] = channel_mode(saved_ch)
    for pulse_key in ("back", "stop", "forth"):
        if pulse_key in saved_ch:
            out[pulse_key] = _clamp_pulse(saved_ch[pulse_key])
    for key in ("min_us", "center_us", "max_us"):
        if key in saved_ch:
            out[key] = _clamp_pulse(saved_ch[key])
    for key in ("angle_min", "angle_max", "angle", "angle_step"):
        if key in saved_ch:
            out[key] = int(saved_ch[key])
    if channel_mode(out) == "positional":
        out["angle"] = clamp_angle(out, out.get("angle", 90))
        out["angle_step"] = max(1, min(45, int(out.get("angle_step", 10))))
        # Ensure ordering
        if out["min_us"] > out["max_us"]:
            out["min_us"], out["max_us"] = out["max_us"], out["min_us"]
    return out


def merge_saved(saved):
    loaded = default_config()
    if not isinstance(saved, dict):
        return loaded

    loaded["cut_signal"] = bool(saved.get("cut_signal", loaded["cut_signal"]))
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
        loaded["channels"][key] = _merge_channel(loaded["channels"][key], ch_cfg)

    # Force dashboard roles: ch0 continuous base, ch1 positional shoulder (unless already set).
    if channel_mode(loaded["channels"]["0"]) != "continuous":
        # Keep pulses but mark continuous if user had old data only.
        loaded["channels"]["0"]["mode"] = "continuous"
    if "mode" not in ((saved.get("channels") or {}).get("1") or {}):
        # Upgrade legacy ch1 to positional MG90S defaults merged with any pulses.
        pos = _positional_channel()
        loaded["channels"]["1"] = _merge_channel(pos, loaded["channels"]["1"])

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

    ui = saved.get("ui") or {}
    if isinstance(ui, dict):
        if "targeting" in ui:
            loaded["ui"]["targeting"] = bool(ui["targeting"])
        if isinstance(ui.get("active_channels"), list) and ui["active_channels"]:
            loaded["ui"]["active_channels"] = [
                int(c) for c in ui["active_channels"] if int(c) in CHANNELS
            ][:5] or list(ACTIVE_CHANNELS)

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
                    base = _merge_channel(base, src[key])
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
    ch_cfg = cfg["channels"][str(ch)]
    if channel_mode(ch_cfg) == "positional":
        return us
    stop = ch_cfg["stop"]
    max_off = int(cfg.get("max_offset_us") or DEFAULT_MAX_OFFSET_US)
    return max(stop - max_off, min(stop + max_off, us))
