# Robotic arm servo panel

Flask web UI for continuous-rotation servos on a **PCA9685** (I2C address `0x40`), meant to run on a Raspberry Pi.

## Quick start

```bash
sudo apt install -y python3-flask
# PCA9685 libs (Pi):
# pip3 install adafruit-blinka adafruit-circuitpython-pca9685 --break-system-packages

cd ~/robotic-arm
python3 servo.py
```

Open `http://<pi-ip>:5000` (find the IP with `hostname -I`). Enter the token printed in the console (also stored in `servo_token.txt`), or set `SERVO_TOKEN` in the environment.

If the PCA9685 is unplugged, the UI still starts in **demo mode** and shows a hardware warning.

## Layout

| File | Role |
|------|------|
| `servo.py` | Entry point — run this |
| `config.py` | Joints, presets, sequences, limits, save/load |
| `hardware.py` | PCA9685 drive, soft speed limit, self-test |
| `claim.py` | Single-operator claim lock |
| `sequences.py` | Timed motion sequences |
| `feedback.py` | Optional GPIO limit switches (+ encoder placeholder) |
| `web.py` | HTTP API + page route |
| `templates/` `static/` | UI, PWA manifest/service worker |

## Controls

- **Hold** a direction to move; release to stop (heartbeat auto-stops after 0.6s if the phone locks).
- **Lock motion**: tap once to run, tap again to stop (latched; no heartbeat timeout).
- **Claim controls**: only the claiming tab can drive / edit; **E-STOP** always works with the API token.
- **Presets** (`home`, `reach`, `fold`, or save your own): store/apply pulse calibrations.
- **Sequences**: run the built-in `demo` wave or add JSON sequences in `servo_config.json`.
- **Reverse** per joint, **rename** joints, **max speed offset** (soft cap from Stop).
- **Self-test**: brief twitch on each channel (requires claim + connected board).
- **Theme**: system / light / dark. Installable as a PWA from the browser.

## Wiring check

```bash
sudo raspi-config   # enable I2C
sudo i2cdetect -y 1 # expect "40"
```

PCA9685: SDA/SCL/GND + logic power; servo power on the board’s V+ rail (do not starve the Pi).

## Limit switches (optional)

In `servo_config.json` (or later via API):

```json
"limits": {
  "enabled": true,
  "active_high": false,
  "pins": { "0": 17, "1": null, "2": null, "3": null, "4": null }
}
```

Uses BCM pin numbers via `RPi.GPIO` when available. An active switch force-stops that channel. **Encoders** are reserved for a later true position-hold upgrade; the UI shows that placeholder.

## Security note

The server binds `0.0.0.0:5000` with a shared token — fine on a trusted LAN, not for the public internet.
