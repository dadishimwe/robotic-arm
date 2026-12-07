"""Joint map, paths, and persisted servo settings."""
import json
import os
import secrets
import tempfile

# Channel index -> joint label (edit names to match your arm)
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
HEARTBEAT_TIMEOUT = 0.6  # seconds without a hold heartbeat before auto-stop
MIN_US, MAX_US = 500, 2500
PCA_ADDRESS = 0x40


def default_config():
    return {
        "cut_signal": False,
        "channels": {
            str(ch): {"back": 1500, "stop": 1600, "forth": 1800} for ch in CHANNELS
        },
    }


def load_config():
    loaded = default_config()
    try:
        with open(CONFIG_FILE) as f:
            saved = json.load(f)
        loaded["cut_signal"] = bool(saved.get("cut_signal", False))
        for ch in CHANNELS:
            ch_cfg = saved.get("channels", {}).get(str(ch), {})
            for key in ("back", "stop", "forth"):
                if key in ch_cfg:
                    val = int(ch_cfg[key])
                    if MIN_US <= val <= MAX_US:
                        loaded["channels"][str(ch)][key] = val
    except (FileNotFoundError, ValueError, TypeError, OSError):
        pass
    return loaded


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
