"""Turning the web API's background service on and off (systemd, per user)."""

from __future__ import annotations

import subprocess

from .transport import PrinterError

UNIT = "inkless-web.service"


def _systemctl(*args: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True,
                              timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        raise PrinterError("This needs systemd. Without it, run: inkless web serve") from None


def installed() -> bool:
    try:
        return _systemctl("cat", UNIT).returncode == 0
    except PrinterError:
        return False


def active() -> bool:
    try:
        return _systemctl("is-active", "--quiet", UNIT).returncode == 0
    except PrinterError:
        return False


def enable() -> None:
    _systemctl("daemon-reload")  # notice a freshly installed unit
    if not installed():
        raise PrinterError("The background service isn't installed. Install Inkless first, or "
                           "run it in a terminal: inkless web serve")
    result = _systemctl("enable", "--now", UNIT)
    if result.returncode != 0:
        raise PrinterError(f"Couldn't start the service: {result.stderr.strip()}")


def disable() -> None:
    result = _systemctl("disable", "--now", UNIT)
    if result.returncode != 0:
        raise PrinterError(f"Couldn't stop the service: {result.stderr.strip()}")
