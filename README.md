# Robotic arm servo panel

Flask web UI for a **PCA9685** (I2C address `0x40`) on a Raspberry Pi. The targeting dashboard focuses on **two axes** for now:

- **CH0 Base** — continuous-rotation MG996R (hold ←/→)
- **CH1 Shoulder** — positional MG90S (tap ↑/↓ in 10° steps, angle readout)

UI is an Anduril-inspired dark HUD with live CSI camera and optional targeting reticle.

## Quick start

```bash
sudo apt install -y python3-flask python3-picamera2
# PCA9685 libs (Pi):
# pip3 install adafruit-blinka adafruit-circuitpython-pca9685 --break-system-packages
# Optional JPEG encode helper (usually pulled in with picamera2):
# sudo apt install -y python3-pil

cd ~/robotic-arm
python3 servo.py
```

Open `http://<pi-ip>:5000` (find the IP with `hostname -I`). Enter the token printed in the console (also stored in `servo_token.txt`), or set `SERVO_TOKEN` in the environment.

If the PCA9685 is unplugged, the UI still starts in **demo mode** and shows a hardware warning.

### Camera (CSI / libcamera)

With a Pi Camera Module connected and `camera_auto_detect=1` in boot config:

1. Unlock the UI with the token.
2. Open the **Camera** panel → **Start** for a live MJPEG view (~640×480).
3. **Snap** downloads a JPEG; **Stop** releases the sensor.

The live `<img>` stream authenticates with `?token=` (same token as the API). If `python3-picamera2` is missing or no sensor is found, the panel shows unavailable and servos still work.

### Servo spins on startup / won’t stop?

Continuous-rotation servos treat the **Stop pulse** as “zero speed.” If that value is wrong (older configs used `1600`), the motor spins even when the UI is idle — and E-STOP used to re-apply that same pulse.

- Boot and **E-STOP** now **cut PWM** (`duty_cycle = 0`).
- Default Stop is **1500 µs**; **Cut signal when stopped** defaults on.
- On the Pi, update or remove a stale config, then restart:

```bash
# either delete and let defaults recreate:
rm ~/robotic-arm/servo_config.json
# or edit channel 0 "stop" toward 1500 (try 1480–1520 until it doesn’t creep)
python3 servo.py
```

Then calibrate Stop under each joint until the shaft doesn’t creep; only then turn off “Cut signal” if you prefer a neutral pulse when idle.

## Layout

| File | Role |
|------|------|
| `servo.py` | Entry point — run this |
| `config.py` | Joints, presets, sequences, limits, save/load |
| `hardware.py` | PCA9685 drive, soft speed limit, self-test |
| `camera.py` | Pi CSI live MJPEG + snapshot (picamera2) |
| `sequences.py` | Timed motion sequences |
| `feedback.py` | Optional GPIO limit switches (+ encoder placeholder) |
| `web.py` | HTTP API + page route |
| `templates/` `static/` | UI, PWA manifest/service worker |

## Controls

- **Hold** a direction to move; release to stop (heartbeat auto-stops after 0.6s if the phone locks).
- **Lock motion**: tap once to run, tap again to stop (latched; no heartbeat timeout).
- **E-STOP** cuts PWM on all channels (works with the API token alone).
- **Presets** (`home`, `reach`, `fold`, or save your own): store/apply pulse calibrations.
- **Sequences**: run the built-in `demo` wave or add JSON sequences in `servo_config.json`.
- **Reverse** per joint, **rename** joints, **max speed offset** (soft cap from Stop).
- **Self-test**: brief twitch on each channel (needs connected board).
- **Camera**: Start/Stop live CSI view + Snap JPEG (needs `python3-picamera2`).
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
