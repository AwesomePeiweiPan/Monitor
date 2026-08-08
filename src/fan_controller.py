#!/usr/bin/env python3
"""Root-side HP OMEN fan controller with strict, predefined modes only."""

from __future__ import annotations

import json
import os
from pathlib import Path
import pwd
import signal
import subprocess
import time


HWMON_ROOT = Path("/sys/devices/platform/hp-wmi/hwmon")
POLL_SECONDS = 3
SMART_FULL_AT = 75.0
SMART_AUTO_AT = 65.0
VALID_MODES = {"auto", "smart", "full"}
running = True


def settings_file() -> Path:
    """Return the selected desktop user's settings without hard-coded homes."""
    username = os.environ.get("MONITOR_USER", "").strip()
    if not username:
        return Path("/nonexistent/settings.json")
    try:
        home = Path(pwd.getpwnam(username).pw_dir)
    except KeyError:
        return Path("/nonexistent/settings.json")
    return home / ".config/desktop-hardware-monitor/settings.json"


def stop_controller(*_args: object) -> None:
    global running
    running = False


def configured_mode() -> str:
    try:
        data = json.loads(settings_file().read_text(encoding="utf-8"))
        mode = data.get("fan_mode", "auto")
        return mode if mode in VALID_MODES else "auto"
    except (OSError, UnicodeError, ValueError, TypeError):
        return "auto"


def pwm_paths() -> list[Path]:
    return list(HWMON_ROOT.glob("hwmon*/pwm1_enable"))


def apply_pwm(value: int) -> bool:
    success = False
    for path in pwm_paths():
        try:
            current = path.read_text(encoding="ascii").strip()
            if current != str(value):
                path.write_text(str(value), encoding="ascii")
            success = True
        except (OSError, UnicodeError):
            continue
    return success


def cpu_temperature() -> float | None:
    for hwmon in Path("/sys/class/hwmon").glob("hwmon*"):
        try:
            if (hwmon / "name").read_text(encoding="ascii").strip() != "coretemp":
                continue
        except (OSError, UnicodeError):
            continue
        for input_path in hwmon.glob("temp*_input"):
            stem = input_path.name.removesuffix("_input")
            try:
                label = (hwmon / f"{stem}_label").read_text(encoding="ascii").strip()
                if label == "Package id 0":
                    return int(input_path.read_text(encoding="ascii")) / 1000.0
            except (OSError, UnicodeError, ValueError):
                continue
    return None


def gpu_temperature() -> float | None:
    try:
        result = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=2,
        )
        return float(result.stdout.strip().splitlines()[0])
    except (
        FileNotFoundError,
        OSError,
        subprocess.TimeoutExpired,
        ValueError,
        IndexError,
    ):
        return None


def hottest_temperature() -> float | None:
    values = [value for value in (cpu_temperature(), gpu_temperature()) if value is not None]
    return max(values) if values else None


def main() -> int:
    signal.signal(signal.SIGTERM, stop_controller)
    signal.signal(signal.SIGINT, stop_controller)

    last_mode: str | None = None
    last_pwm: int | None = None
    smart_full = False

    try:
        while running:
            mode = configured_mode()
            if mode != last_mode:
                smart_full = False
                last_mode = mode

            temperature: float | None = None
            if mode == "full":
                desired_pwm = 0
            elif mode == "auto":
                desired_pwm = 2
            else:
                temperature = hottest_temperature()
                if temperature is not None:
                    if smart_full and temperature <= SMART_AUTO_AT:
                        smart_full = False
                    elif not smart_full and temperature >= SMART_FULL_AT:
                        smart_full = True
                desired_pwm = 0 if smart_full else 2

            if desired_pwm != last_pwm or mode != last_mode:
                last_pwm = desired_pwm if apply_pwm(desired_pwm) else None
                suffix = "" if temperature is None else f" at {temperature:.0f}C"
                print(f"fan mode={mode} pwm_enable={desired_pwm}{suffix}", flush=True)
            elif not pwm_paths():
                last_pwm = None

            time.sleep(POLL_SECONDS)
    finally:
        apply_pwm(2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
