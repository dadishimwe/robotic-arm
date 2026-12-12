# Robotic arm servo panel

Flask web UI for a **PCA9685** (I2C address `0x40`) on a Raspberry Pi. Targeting dashboard:

- **CH0 Base** — continuous-rotation MG996R (hold ←/→, Soft/Norm/Hard slew)
- **CH1 Shoulder** — positional MG90S (±10°, click-to-aim, soft angle limits)
- **CH2 Elbow** — positional (same angle API as shoulder)

Lattice-inspired dark HUD with CSI (or USB) camera, reticle, arming gate, and session log.

## Quick start

```bash
sudo apt install -y python3-flask python3-picamera2 python3-pil
# Optional USB webcam fallback:
# sudo apt install -y python3-opencv
# PCA9685 libs (Pi):
# pip3 install adafruit-blinka adafruit-circuitpython-pca9685 --break-system-packages

cd ~/robotic-arm
python3 servo.py
```

Open `http://<pi-ip>:5000`. Console prints:

- **Operator token** (`servo_token.txt` / `SERVO_TOKEN`) — full control
- **Viewer token** (`servo_viewer_token.txt` / `SERVO_VIEWER_TOKEN`) — read + live stream only

### Safety

1. Leave **ARMED** off until ready. Drive APIs reject motion while disarmed.
2. **LOCK base** only latches CR spin; it is **not** arming.
3. **E-STOP** (or Escape) cuts PWM and disarms.
4. PCA loss (or optic stream failure while armed) triggers **auto E-STOP**.

### Camera

1. Unlock → **CAM ON** for MJPEG (default **LQ** 480×360; toggle **HQ**).
2. **SNAP** downloads a JPEG and stores it under `snaps/` with an aim mark.
3. Gallery lives under MORE. CSI is preferred; if busy/missing, USB `/dev/video0` is used.
4. Video calls on the Pi need **CAM OFF** first (exclusive camera lock).

### Click-to-aim

With **ARMED** + **TARGETING**, click the optic: horizontal offset bursts the base; vertical nudges the shoulder. Gains live in `ui.aim_*` (`/api/ui`).

### Shoulder calibration

Defaults map **0–180°** across **600–2400 µs** with soft limits **10–170°**. Widen/narrow µs under Calibrate if the horn travel still feels short. Existing `servo_config.json` values are kept until you save new cal.

## Power / wiring checklist

- Dedicated **servo PSU** on PCA9685 V+ (do not power big servos from the Pi 5V pin).
- **Shared GND** between Pi, PCA9685 logic, and servo supply.
- PCA9685 **OE** tied to GND (or driven low) so outputs are enabled.
- Confirm I2C: `sudo i2cdetect -y 1` → `40`.

## Layout

| File | Role |
|------|------|
| `servo.py` | Entry point |
| `config.py` | Joints, presets, UI prefs, tokens |
| `hardware.py` | PCA9685, arming, slew, watchdog |
| `camera.py` | CSI/USB MJPEG, snap gallery |
| `session_log.py` | `servo_session.jsonl` events |
| `web.py` | HTTP API + auth roles |
| `templates/` `static/` | HUD UI |

## Controls

- **ARMED** — permission to move
- **Hold** L/R or gamepad stick — base CR; Soft/Norm/Hard changes offset scale
- **U/D** — shoulder; **Q/A** — elbow
- **HOME** / **PARK** — positional-aware presets (PARK disarms)
- **Session** list — recent operator events

## Security note

Binds `0.0.0.0:5000` with shared tokens — trusted LAN only, not the public internet.
