"""
Web control panel for continuous-rotation servos on a PCA9685.

Install:   sudo apt install -y python3-flask      (or: pip3 install flask --break-system-packages)
Run:       python3 servo.py
Open:      http://<pi-ip-address>:5000   (find the address with: hostname -I)

Hold a button to move a servo; let go and it stops. Enable Lock controls to tap
once to run and tap again to stop. If the browser disconnects or the phone locks
while holding (not locked), the server stops the servo after 0.6 s.
Settings are saved to servo_config.json next to this file.

If the PCA9685 is missing, the web UI still starts and shows a hardware warning.

Auth: set SERVO_TOKEN in the environment, or a token is created in servo_token.txt
on first run. Enter that token once in the browser (stored for the tab session).
"""
import os

import hardware as hw
from config import CHANNELS, JOINTS, TOKEN_FILE, load_config, load_or_create_token
from web import app, set_api_token


def main():
    cfg = load_config()
    hw.set_config(cfg)
    token = load_or_create_token()
    set_api_token(token)

    ok = hw.init_hardware()
    with hw.lock:
        for ch in CHANNELS:
            hw.release(ch)
    hw.start_watchdog()

    print("Servo token:", token)
    if not os.environ.get("SERVO_TOKEN"):
        print("Token file:", TOKEN_FILE)
    print("Joints:", ", ".join(f"{ch}:{JOINTS[ch]}" for ch in CHANNELS))
    if ok:
        print(f"PCA9685 connected at {hw.hardware['address']}")
    else:
        print(f"WARNING: no PCA9685 at {hw.hardware['address']} — UI running in demo mode")
        print("  ", hw.hardware["error"])
    print("Open http://<pi-ip>:5000 and enter the token once.")

    try:
        app.run(host="0.0.0.0", port=5000, threaded=True, debug=False)
    finally:
        hw.shutdown()


if __name__ == "__main__":
    main()
