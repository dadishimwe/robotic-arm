#!/usr/bin/env python3
"""Isolated positional-servo test for PCA9685.

Does NOT use Flask, web.py, or the continuous-rotation Back/Stop/Forth model.
Goal: send absolute pulse widths and observe whether each servo moves to a
target and holds, or spins continuously (CR / miswired / wrong servo type).

Run on the Raspberry Pi (I2C enabled, PCA9685 at 0x40):

    cd ~/robotic-arm
    python3 positional_test.py

Safety:
  - Starts with all PWM cut (duty_cycle = 0)
  - Conservative default pulse window (1000–2000 µs)
  - Type 'cut' or Ctrl+C to silence outputs
  - Test ONE channel at a time; keep clear of the arm
"""
from __future__ import annotations

import atexit
import sys
import time

# Match the existing project board settings without importing continuous-rotation logic.
PCA_ADDRESS = 0x40
PWM_FREQ_HZ = 50
FRAME_US = 20_000  # 50 Hz → 20 ms period
CHANNELS = (0, 1, 2, 3, 4)
JOINT_NAMES = {
    0: "Base",
    1: "Shoulder",
    2: "Elbow",
    3: "Wrist",
    4: "Gripper",
}

# Conservative test window. Widen only after a joint proves positional + safe.
SAFE_MIN_US = 1000
SAFE_MAX_US = 2000
DEFAULT_CENTER_US = 1500

# Suggested probe targets (µs). Adjust after you confirm positional behaviour.
PROBE_TARGETS = (1200, 1500, 1800)

pca = None


def us_to_duty(us: int) -> int:
    us = max(500, min(2500, int(us)))
    return int((us / FRAME_US) * 65535)


def connect():
    global pca
    import board
    import busio
    from adafruit_pca9685 import PCA9685

    i2c = busio.I2C(board.SCL, board.SDA)
    device = PCA9685(i2c, address=PCA_ADDRESS)
    device.frequency = PWM_FREQ_HZ
    pca = device
    cut_all()
    print(f"Connected PCA9685 @ 0x{PCA_ADDRESS:02x}, {PWM_FREQ_HZ} Hz")
    print("All channels silenced (PWM cut).")


def cut_channel(ch: int) -> None:
    if pca is None:
        return
    pca.channels[ch].duty_cycle = 0


def cut_all() -> None:
    if pca is None:
        return
    for ch in range(16):
        try:
            pca.channels[ch].duty_cycle = 0
        except Exception:
            pass


def set_pulse_us(ch: int, us: int) -> int:
    """Write an absolute pulse. Returns the clamped value actually sent."""
    if pca is None:
        raise RuntimeError("PCA9685 not connected")
    us = max(SAFE_MIN_US, min(SAFE_MAX_US, int(us)))
    pca.channels[ch].duty_cycle = us_to_duty(us)
    return us


def shutdown() -> None:
    try:
        cut_all()
        if pca is not None:
            pca.deinit()
    except Exception:
        pass


def prompt(msg: str) -> str:
    try:
        return input(msg).strip()
    except EOFError:
        return "q"


def parse_channel(raw: str) -> int | None:
    if not raw:
        return None
    try:
        ch = int(raw)
    except ValueError:
        return None
    if ch not in CHANNELS:
        return None
    return ch


def show_help() -> None:
    print(
        """
Commands
  ch <n>           Select channel 0–4
  us <pulse>       Go to absolute pulse (µs), e.g.  us 1500
  center           Go to 1500 µs
  probe            Step through 1200 → 1500 → 1800 (waits between steps)
  hold <sec>       Keep current PWM for N seconds (default 3), then stay
  cut              Cut PWM on selected channel
  cutall           Cut PWM on all channels
  sweep            Slow sweep SAFE_MIN → SAFE_MAX → center (observe hold vs spin)
  info             Show current selection / limits
  help             Show this help
  q                Quit (cuts all PWM)

What to watch for
  Positional MG996R: horn moves toward the target and STOPS / holds.
  Continuous-rotation: horn keeps spinning while the pulse is applied.
  If 1600 µs causes endless 360° rotation, treat that channel as CR or
  defective for positional use — software redesign alone will not fix that.
""".strip()
    )


def run_probe(ch: int) -> None:
    print(f"Probe on ch {ch} ({JOINT_NAMES[ch]}). Watch for move-and-hold vs spin.")
    for us in PROBE_TARGETS:
        applied = set_pulse_us(ch, us)
        print(f"  → {applied} µs  (Enter=next, c=cut/abort)")
        ans = prompt("    ")
        if ans.lower() in ("c", "cut", "q"):
            cut_channel(ch)
            print("  cut.")
            return
    print("  Probe finished. PWM still active at last target. Type 'cut' when done.")


def run_sweep(ch: int) -> None:
    print(f"Sweep ch {ch}: {SAFE_MIN_US} → {SAFE_MAX_US} → {DEFAULT_CENTER_US}")
    print("Ctrl+C aborts and cuts PWM.")
    try:
        for us in range(SAFE_MIN_US, SAFE_MAX_US + 1, 20):
            set_pulse_us(ch, us)
            print(f"  {us} µs", end="\r")
            time.sleep(0.05)
        print()
        for us in range(SAFE_MAX_US, DEFAULT_CENTER_US - 1, -20):
            set_pulse_us(ch, us)
            print(f"  {us} µs", end="\r")
            time.sleep(0.05)
        print()
        set_pulse_us(ch, DEFAULT_CENTER_US)
        print(f"  Held at {DEFAULT_CENTER_US} µs (type 'cut' to silence).")
    except KeyboardInterrupt:
        cut_channel(ch)
        print("\n  Sweep aborted; channel cut.")


def main() -> int:
    print("=== Positional servo test (isolated) ===")
    print("Existing continuous-rotation app is NOT modified.\n")
    show_help()

    try:
        connect()
    except Exception as exc:
        print(f"Failed to open PCA9685: {exc}", file=sys.stderr)
        print("Check: I2C enabled, wiring, `sudo i2cdetect -y 1` shows 40.", file=sys.stderr)
        return 1

    atexit.register(shutdown)
    ch = 0
    print(f"\nSelected channel {ch} ({JOINT_NAMES[ch]}).")

    while True:
        raw = prompt(f"[ch{ch} {JOINT_NAMES[ch]}] > ")
        if not raw:
            continue
        parts = raw.split()
        cmd = parts[0].lower()

        try:
            if cmd in ("q", "quit", "exit"):
                cut_all()
                print("All PWM cut. Bye.")
                return 0

            if cmd in ("h", "help", "?"):
                show_help()
                continue

            if cmd == "info":
                print(
                    f"  channel={ch} ({JOINT_NAMES[ch]})\n"
                    f"  safe window={SAFE_MIN_US}–{SAFE_MAX_US} µs\n"
                    f"  center={DEFAULT_CENTER_US} µs\n"
                    f"  pca=0x{PCA_ADDRESS:02x} @ {PWM_FREQ_HZ} Hz"
                )
                continue

            if cmd == "ch":
                if len(parts) < 2:
                    print("  usage: ch <0-4>")
                    continue
                nxt = parse_channel(parts[1])
                if nxt is None:
                    print("  channel must be 0–4")
                    continue
                cut_channel(ch)
                ch = nxt
                print(f"  selected {ch} ({JOINT_NAMES[ch]}); previous channel cut.")
                continue

            if cmd == "us":
                if len(parts) < 2:
                    print("  usage: us <pulse_us>")
                    continue
                applied = set_pulse_us(ch, int(float(parts[1])))
                print(f"  ch{ch} → {applied} µs (clamped to {SAFE_MIN_US}–{SAFE_MAX_US})")
                continue

            if cmd == "center":
                applied = set_pulse_us(ch, DEFAULT_CENTER_US)
                print(f"  ch{ch} → {applied} µs")
                continue

            if cmd == "probe":
                run_probe(ch)
                continue

            if cmd == "hold":
                sec = float(parts[1]) if len(parts) > 1 else 3.0
                sec = max(0.5, min(60.0, sec))
                print(f"  holding PWM {sec:.1f}s …")
                time.sleep(sec)
                print("  still driving last pulse (use 'cut' to silence).")
                continue

            if cmd == "cut":
                cut_channel(ch)
                print(f"  ch{ch} PWM cut.")
                continue

            if cmd == "cutall":
                cut_all()
                print("  all channels cut.")
                continue

            if cmd == "sweep":
                run_sweep(ch)
                continue

            print("  unknown command — type 'help'")
        except ValueError:
            print("  invalid number")
        except KeyboardInterrupt:
            cut_all()
            print("\nInterrupted — all PWM cut.")
            return 0
        except Exception as exc:
            cut_all()
            print(f"  error: {exc} (PWM cut)")


if __name__ == "__main__":
    sys.exit(main())
