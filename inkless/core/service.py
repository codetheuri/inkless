"""Turning background services on and off (systemd, per user)."""

from __future__ import annotations

import subprocess

from .transport import PrinterError

WEB = "inkless-web.service"  # websites and scripts
IPP = "inkless-ipp.service"  # driverless system printers
SHARE = "inkless-share.service"  # phones and other computers


def _systemctl(*args: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True,
                              timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        raise PrinterError("This needs systemd. Without it, run "
                           "“inkless web serve”, “inkless share serve” or "
                           "“inkless ipp-serve” yourself.") from None


def installed(unit: str) -> bool:
    try:
        return _systemctl("cat", unit).returncode == 0
    except PrinterError:
        return False


def active(unit: str) -> bool:
    try:
        return _systemctl("is-active", "--quiet", unit).returncode == 0
    except PrinterError:
        return False


def enable(unit: str) -> None:
    _systemctl("daemon-reload")  # notice a freshly installed unit
    if not installed(unit):
        raise PrinterError("The background service isn't installed. Install the .deb package "
                           "or run ./install.sh, then try again.")
    result = _systemctl("enable", "--now", unit)
    if result.returncode != 0:
        raise PrinterError(f"Couldn't start the service: {result.stderr.strip()}")


def restart(unit: str) -> None:
    """Make a running service notice changed settings."""
    result = _systemctl("restart", unit)
    if result.returncode != 0:
        raise PrinterError(f"Couldn't start the service: {result.stderr.strip()}")


def disable(unit: str) -> None:
    result = _systemctl("disable", "--now", unit)
    if result.returncode != 0:
        raise PrinterError(f"Couldn't stop the service: {result.stderr.strip()}")
