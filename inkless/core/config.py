"""Settings, kept as JSON in ~/.config/inkless/config.json."""

from __future__ import annotations

import json
import os
from dataclasses import asdict
from typing import Any

from .paper import DEFAULT_PAPER
from .transport import PrinterInfo
from .tuning import Tuning

DEFAULTS: dict[str, Any] = {
    "printer": None,  # PrinterInfo.to_dict() of the chosen printer
    "bluetooth_printers": [],  # Bluetooth printers found before
    "paper": DEFAULT_PAPER,
    "feed_mm": 12.0,  # paper fed after each print, so it clears the tear bar
    "cut": False,  # send a cut command (only for printers with a cutter)
    "tuning": {},  # darkness and speed, for each printer
    "offer_system_printer": True,  # suggest adding the printer to CUPS
    "zoom": "fit",  # or a number: 1, 1.5, 2, ...
}


def config_dir() -> str:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "inkless")


def state_dir() -> str:
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return os.path.join(base, "inkless")


def _path() -> str:
    return os.path.join(config_dir(), "config.json")


def load() -> dict[str, Any]:
    config = dict(DEFAULTS)
    try:
        with open(_path(), encoding="utf-8") as fh:
            stored = json.load(fh)
        if isinstance(stored, dict):
            config.update({k: v for k, v in stored.items() if k in DEFAULTS})
    except (OSError, ValueError):
        pass
    return config


def save(config: dict[str, Any]) -> None:
    os.makedirs(config_dir(), exist_ok=True)
    tmp = _path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(config, fh, indent=2)
    os.replace(tmp, _path())


def saved_printer(config: dict[str, Any]) -> PrinterInfo | None:
    data = config.get("printer")
    return PrinterInfo.from_dict(data) if isinstance(data, dict) else None


def remembered_bluetooth(config: dict[str, Any]) -> list[PrinterInfo]:
    printers = []
    for item in config.get("bluetooth_printers") or []:
        info = PrinterInfo.from_dict(item) if isinstance(item, dict) else None
        if info and info.kind == "bluetooth":
            printers.append(info)
    return printers


def _tuning_key(info: PrinterInfo) -> str:
    # /dev/usb/lpN changes when printers are plugged in; the USB ID doesn't.
    return f"usb:{info.usb_id}" if info.kind == "usb" and info.usb_id else info.key


def tuning_for(config: dict[str, Any], info: PrinterInfo) -> Tuning:
    stored = config.get("tuning")
    return Tuning.from_dict(stored.get(_tuning_key(info)) if isinstance(stored, dict) else None)


def set_tuning(config: dict[str, Any], info: PrinterInfo, tuning: Tuning) -> None:
    stored = config.get("tuning")
    config["tuning"] = {**(stored if isinstance(stored, dict) else {}),
                        _tuning_key(info): asdict(tuning)}


def remember_printer(config: dict[str, Any], info: PrinterInfo) -> None:
    """Make ``info`` the chosen printer (and remember it if Bluetooth)."""
    config["printer"] = info.to_dict()
    if info.kind == "bluetooth":
        others = [p for p in remembered_bluetooth(config) if p.address != info.address]
        config["bluetooth_printers"] = [info.to_dict()] + [p.to_dict() for p in others][:9]
