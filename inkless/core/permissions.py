"""Letting the person at the computer use USB printers without sudo.

USB printer device files belong to the ``lp`` group. Instead of asking people
to join that group (and log out and back in), Inkless installs one udev rule
that tags printer devices with ``uaccess``: systemd then gives whoever is
logged in at the desk access to them, the same way it does for webcams and
sound cards.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from importlib import resources

RULE_PATH = "/etc/udev/rules.d/60-inkless.rules"
RULE_NAME = "60-inkless.rules"

_INSTALL_SCRIPT = (
    'install -m 0644 "$1" ' + RULE_PATH + " && "
    "udevadm control --reload-rules && "
    "udevadm trigger --subsystem-match=usbmisc --action=change && "
    "udevadm settle --timeout=5"
)


def rule_text() -> str:
    return resources.files("inkless.data").joinpath(RULE_NAME).read_text(encoding="utf-8")


def rule_installed() -> bool:
    return os.path.exists(RULE_PATH)


def has_seat_manager() -> bool:
    """uaccess needs systemd-logind (or elogind) managing the seat."""
    return os.path.isdir("/run/systemd/seats")


def manual_instructions() -> str:
    return (
        "Run this once, then log out and back in:\n"
        "    sudo usermod -aG lp $USER"
    )


def install_rule() -> tuple[bool, str]:
    """Install the udev rule, asking for the admin password with pkexec.

    Returns (success, message for the user).
    """
    if not has_seat_manager():
        return False, "This system doesn't manage seats with systemd.\n" + manual_instructions()
    if shutil.which("pkexec") is None:
        return False, "pkexec isn't installed, so Inkless can't ask for permission.\n" + (
            "Install the rule by hand:\n"
            f"    sudo cp inkless/data/{RULE_NAME} {RULE_PATH}\n"
            "    sudo udevadm control --reload-rules && sudo udevadm trigger"
        )
    with tempfile.NamedTemporaryFile("w", suffix=".rules", delete=False) as tmp:
        tmp.write(rule_text())
        rule_tmp = tmp.name
    try:
        os.chmod(rule_tmp, 0o644)
        result = subprocess.run(
            ["pkexec", "/bin/sh", "-c", _INSTALL_SCRIPT, "inkless-fix-permissions", rule_tmp],
            capture_output=True,
            text=True,
            timeout=300,
        )
    except subprocess.TimeoutExpired:
        return False, "Timed out waiting for the password dialog."
    finally:
        os.unlink(rule_tmp)
    if result.returncode == 0:
        return True, "Done. USB printers now work without sudo."
    if result.returncode in (126, 127):
        return False, "Permission wasn't granted."
    detail = (result.stderr or result.stdout).strip()
    return False, f"Couldn't install the permission rule.\n{detail}"
