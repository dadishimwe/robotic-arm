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

1. Unlock → **CAM ON** for MJPEG; pick **RES** (LQ 640×480 / HQ 720p / UHD 1080p).
2. **SNAP** downloads a JPEG and stores it under `snaps/` with an aim mark.
3. Gallery lives under MORE. CSI is preferred; if busy/missing, USB `/dev/video0` is used.
4. Video calls on the Pi need **CAM OFF** first (exclusive camera lock). Leave CAM OFF when idle for days.
5. **CAM OFF** closes the CSI/USB sensor only. It does **not** cut power to night-vision side IR LED boards (they stay lit and warm if plugged in).
6. **TRACK** (Settings) — optional motion center-lock (OpenCV). Needs **CAM ON** + **ARMED**. Off by default; E-STOP / CAM OFF / disarm / TRACK off kill it. Base moves only as short pulses with cooldown and a same-direction limit so it cannot spin in circles. Install: `sudo apt install -y python3-opencv`.

### Night-vision IR LEDs (heat)

Typical “5MP fish-eye night vision” modules hardwire the side IR boards to camera power. Software cannot turn them off without an external switch.

**Today (no MOSFET):** Unplug the **2-pin IR jumper cables** between the camera board and each side LED board. Leave them disconnected for daytime / heat; plug back in only for dark night-vision use. Do **not** drive the LEDs from a Pi GPIO pin directly (overcurrent risk).

**Later (optional GPIO switch):** Add a logic-level **N-MOSFET** (e.g. IRLZ44N / AO3400-class) or a 3.3V-logic MOSFET/relay module; ~220Ω gate resistor; ~10kΩ gate pull-down to GND so LEDs default **OFF** on boot. Low-side switch: interrupt the IR boards’ **GND** (or V+) feed — MOSFET drain → LED side of the cut, source → GND, gate → a free BCM GPIO. Keep IR on the camera’s LED supply; never put PCA9685/servo voltage on that path. Once wired, IR on/off can be tied to CAM ON/OFF behind a config pin (disabled until `ui.ir_gpio` is set).

### Always-on (AC + Twingate)

For multi-day remote use: keep Pi and PCA **V+** on **AC/SMPS**, reach the HUD over **Twingate** (do **not** port-forward `:5000`).

1. Reserve a stable LAN IP for the Pi.
2. Twingate Resource → that IP, port **5000** (or the Pi host).
3. Install the systemd unit so the app returns after reboot:

```bash
cd ~/robotic-arm
sudo cp deploy/arm-control.service /etc/systemd/system/
# Edit User=/WorkingDirectory=/ExecStart= if your home path differs
sudo systemctl daemon-reload
sudo systemctl enable --now arm-control
sudo systemctl status arm-control
```

4. After a power blip: UI comes back via systemd; confirm SMPS → PCA **V+** before **ARMED**.
5. Idle safety: if left **ARMED** with no operator activity, the server **auto-disarms** after `ui.idle_disarm_min` minutes (default **10**).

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
| `session_log.py` | `servo_session.jsonl` events (auto-trim ~2 MB) |
| `web.py` | HTTP API + auth roles |
| `deploy/arm-control.service` | systemd unit for always-on |
| `templates/` `static/` | HUD UI |

## Controls

- **ARMED** — permission to move
- **Hold** L/R or gamepad stick — base CR; Soft/Norm/Hard changes offset scale
- **U/D** — shoulder; **Q/A** — elbow
- **HOME** / **PARK** — positional-aware presets (PARK disarms)
- **Session** list — recent operator events

## Security note

Binds `0.0.0.0:5000` with shared tokens — fine on a trusted LAN or via **Twingate**, not for the raw public internet.
