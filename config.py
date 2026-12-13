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
# Targeting dashboard: base CR + shoulder + elbow positional.
ACTIVE_CHANNELS = [0, 1, 2]

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE_DIR, "servo_config.json")
TOKEN_FILE = os.path.join(BASE_DIR, "servo_token.txt")
VIEWER_TOKEN_FILE = os.path.join(BASE_DIR, "servo_viewer_token.txt")
SNAPS_DIR = os.path.join(BASE_DIR, "snaps")
HEARTBEAT_TIMEOUT = 0.6
CLAIM_TIMEOUT = 8.0
MIN_US, MAX_US = 500, 2500
DEFAULT_MAX_OFFSET_US = 400
PCA_ADDRESS = 0x40
# Base CR slew tiers: fraction of configured back/forth offset from stop.
SLEW_SCALES = {"soft": 0.45, "norm": 1.0, "hard": 1.55}


def _continuous_channel():
    return {
        "mode": "continuous",
        "back": 1400,
        "stop": 1500,
        "forth": 1600,
    }


def _positional_channel(angle=90, soft_min=10, soft_max=170):
    # Wider µs window so HUD 0–180° maps closer to real MG90S throw.
    return {
        "mode": "positional",
        "min_us": 600,
        "center_us": 1500,
        "max_us": 2400,
        "angle_min": 0,
        "angle_max": 180,
        "soft_min": soft_min,
        "soft_max": soft_max,
        "angle": angle,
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
            chans[str(ch)] = _positional_channel(angle=90, soft_min=10, soft_max=170)
        elif ch == 2:
            chans[str(ch)] = _positional_channel(angle=90, soft_min=15, soft_max=165)
        else:
            chans[str(ch)] = _continuous_channel()
    return chans


def _default_presets(channels):
    home = {k: dict(v) for k, v in channels.items()}
    reach = {k: dict(v) for k, v in channels.items()}
    fold = {k: dict(v) for k, v in channels.items()}
    if "1" in reach:
        reach["1"]["angle"] = 120
    if "2" in reach:
        reach["2"]["angle"] = 60
    if "1" in fold:
        fold["1"]["angle"] = 20
    if "2" in fold:
        fold["2"]["angle"] = 30
    return {
        "home": {"label": "HOME", "channels": home},
        "reach": {"label": "Reach", "channels": reach},
        "fold": {"label": "PARK", "channels": fold},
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
            "track_motion": False,
            "slew": "norm",
            "cam_quality": "lq",
            "aim_base_ms": 160,
            "aim_shoulder_deg": 12,
            "aim_deadzone": 0.05,
            "track_deadzone": 0.15,
            "track_base_ms": 100,
            "track_cooldown_ms": 450,
            "track_shoulder_deg": 6,
            "track_same_dir_limit": 3,
            "track_lost_frames": 8,
            "idle_disarm_min": 10,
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
    if ch_cfg.get("soft_min") is not None:
        a_min = max(a_min, int(ch_cfg["soft_min"]))
    if ch_cfg.get("soft_max") is not None:
        a_max = min(a_max, int(ch_cfg["soft_max"]))
    if a_min > a_max:
        a_min, a_max = a_max, a_min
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
    for key in ("angle_min", "angle_max", "angle", "angle_step", "soft_min", "soft_max"):
        if key in saved_ch and saved_ch[key] is not None:
            out[key] = int(saved_ch[key])
    if channel_mode(out) == "positional":
        if "soft_min" not in out:
            out["soft_min"] = 10
        if "soft_max" not in out:
            out["soft_max"] = 170
        out["angle"] = clamp_angle(out, out.get("angle", 90))
        out["angle_step"] = max(1, min(45, int(out.get("angle_step", 10))))
        # Ensure ordering
        if out["min_us"] > out["max_us"]:
            out["min_us"], out["max_us"] = out["max_us"], out["min_us"]
        if out.get("soft_min", 0) > out.get("soft_max", 180):
            out["soft_min"], out["soft_max"] = out["soft_max"], out["soft_min"]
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

    # Force dashboard roles: ch0 CR base; ch1 shoulder + ch2 elbow positional.
    if channel_mode(loaded["channels"]["0"]) != "continuous":
        loaded["channels"]["0"]["mode"] = "continuous"
    saved_chans = saved.get("channels") or {}
    if "mode" not in (saved_chans.get("1") or {}):
        loaded["channels"]["1"] = _merge_channel(_positional_channel(), loaded["channels"]["1"])
    else:
        loaded["channels"]["1"]["mode"] = "positional"
    # Elbow is always positional on this dashboard.
    loaded["channels"]["2"] = _merge_channel(
        _positional_channel(angle=90, soft_min=15, soft_max=165),
        loaded["channels"]["2"],
    )
    loaded["channels"]["2"]["mode"] = "positional"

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
        # Never resume hunting across restart; operator must re-enable TRACK.
        loaded["ui"]["track_motion"] = False
        slew = str(ui.get("slew") or loaded["ui"].get("slew") or "norm").lower()
        loaded["ui"]["slew"] = slew if slew in SLEW_SCALES else "norm"
        cq = str(ui.get("cam_quality") or loaded["ui"].get("cam_quality") or "lq").lower()
        loaded["ui"]["cam_quality"] = cq if cq in ("lq", "hq", "uhd") else "lq"
        for key, lo, hi, default in (
            ("aim_base_ms", 40, 400, 160),
            ("aim_shoulder_deg", 1, 30, 12),
            ("idle_disarm_min", 1, 240, 10),
            ("track_base_ms", 40, 150, 100),
            ("track_cooldown_ms", 200, 2000, 450),
            ("track_shoulder_deg", 1, 15, 6),
            ("track_same_dir_limit", 1, 8, 3),
            ("track_lost_frames", 3, 30, 8),
        ):
            raw = ui.get(key, loaded["ui"].get(key, default))
            try:
                loaded["ui"][key] = max(lo, min(hi, int(raw)))
            except (TypeError, ValueError):
                loaded["ui"][key] = default
        try:
            dz = float(ui.get("aim_deadzone", loaded["ui"].get("aim_deadzone", 0.05)))
            loaded["ui"]["aim_deadzone"] = max(0.0, min(0.4, dz))
        except (TypeError, ValueError):
            loaded["ui"]["aim_deadzone"] = 0.05
        try:
            tdz = float(ui.get("track_deadzone", loaded["ui"].get("track_deadzone", 0.15)))
            loaded["ui"]["track_deadzone"] = max(0.05, min(0.5, tdz))
        except (TypeError, ValueError):
            loaded["ui"]["track_deadzone"] = 0.15
        # Dashboard always exposes base + shoulder + elbow.
        loaded["ui"]["active_channels"] = list(ACTIVE_CHANNELS)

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


def _load_or_create_token_file(path, env_key):
    env = os.environ.get(env_key, "").strip()
    if env:
        return env
    try:
        with open(path) as f:
            token = f.read().strip()
        if token:
            return token
    except FileNotFoundError:
        pass
    token = secrets.token_urlsafe(16)
    with open(path, "w") as f:
        f.write(token + "\n")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return token


def load_or_create_token():
    return _load_or_create_token_file(TOKEN_FILE, "SERVO_TOKEN")


def load_or_create_viewer_token():
    return _load_or_create_token_file(VIEWER_TOKEN_FILE, "SERVO_VIEWER_TOKEN")


def ensure_snaps_dir():
    try:
        os.makedirs(SNAPS_DIR, exist_ok=True)
    except OSError:
        pass
    return SNAPS_DIR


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
