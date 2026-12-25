"""High-level helpers shared by the app and the command line: which printers
exist, which one to use, and printing a rendered image on it."""

from __future__ import annotations

import threading

from PIL import Image

from . import config as cfg
from .escpos import INITIALIZE, encode_job, feed, raster
from .paper import get_paper
from .templates import darkness_strips
from .transport import (
    PrinterError,
    PrinterInfo,
    Progress,
    find_bluetooth_printers,
    find_usb_printers,
    send,
    send_parts,
)
from .tuning import Tuning


def list_printers(config: dict, *, ask_bluez: bool = True) -> list[PrinterInfo]:
    """USB printers plugged in now, then Bluetooth printers we know of."""
    printers = find_usb_printers()
    bluetooth = {p.address: p for p in cfg.remembered_bluetooth(config)}
    if ask_bluez:
        try:
            for p in find_bluetooth_printers():
                bluetooth.setdefault(p.address, p)
        except PrinterError:
            pass
    return printers + list(bluetooth.values())


def default_printer(config: dict, printers: list[PrinterInfo]) -> PrinterInfo | None:
    """The saved printer if it's still around, else the best guess."""
    saved = cfg.saved_printer(config)
    if saved:
        for p in printers:
            if p.key == saved.key:
                return p
        if saved.wireless:
            return saved  # Bluetooth printers don't need to be "present" to try
        # A USB printer may come back on a different lpN after replugging.
        for p in printers:
            if p.kind == "usb" and p.name == saved.name:
                return p
    usb = [p for p in printers if p.kind == "usb"]
    if usb:
        return usb[0]
    return printers[0] if printers else None


def print_image(
    image: Image.Image,
    printer: PrinterInfo,
    config: dict,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> None:
    paper = get_paper(config.get("paper"))
    data = encode_job(
        image,
        feed_dots=paper.mm(float(config.get("feed_mm", 12.0))),
        cut_paper=bool(config.get("cut", False)),
    )
    send(printer, cfg.tuning_for(config, printer).wrap(data), progress, cancel)


def print_darkness_test(
    printer: PrinterInfo,
    config: dict,
    commands: str,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> None:
    """The same strip at every darkness, starting with an untouched printer."""
    paper = get_paper(config.get("paper"))
    parts = []
    for level, image in darkness_strips(paper.id, commands, printer.cat):
        tuning = Tuning(level, commands=commands)
        parts.append(tuning.begin() + raster(image) + feed(paper.mm(2)) + tuning.end())
    parts[0] = INITIALIZE + parts[0]
    parts[-1] += feed(paper.mm(float(config.get("feed_mm", 12.0))))
    send_parts(printer, parts, progress, cancel)
