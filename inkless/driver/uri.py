"""Printer addresses as CUPS stores them.

    inkless://usb/0483/5840
    inkless://bluetooth/00-11-22-33-44-55?name=MP583
    inkless://ble/00-11-22-33-44-55?name=MPT-II       (Low Energy)
"""

from __future__ import annotations

import re
from urllib.parse import parse_qs, quote, urlsplit

from ..core.transport import (
    MAC_RE, PrinterError, PrinterInfo, bluetooth_info, find_usb_printers,
)

SCHEME = "inkless"


def uri_for(info: PrinterInfo) -> str:
    if info.kind == "usb":
        if not re.fullmatch(r"[0-9a-f]{4}:[0-9a-f]{4}", info.usb_id):
            raise PrinterError("This USB printer doesn't identify itself, so it can't be added.")
        return f"{SCHEME}://usb/" + info.usb_id.replace(":", "/")
    address = info.address.upper().replace(":", "-")
    return f"{SCHEME}://{info.kind}/{address}?name={quote(info.name, safe='')}"


def printer_for(uri: str) -> PrinterInfo:
    """The printer a URI points to. Raises PrinterError if it's a USB printer
    that isn't plugged in, ValueError if the URI makes no sense."""
    parts = urlsplit(uri)
    path = parts.path.strip("/")
    if parts.scheme == SCHEME and parts.netloc in ("bluetooth", "ble"):
        address = path.replace("-", ":").upper()
        if MAC_RE.match(address):
            name = parse_qs(parts.query).get("name", [address])[0]
            return bluetooth_info(parts.netloc, address, name)
    if parts.scheme == SCHEME and parts.netloc == "usb":
        usb_id = path.replace("/", ":").lower()
        if re.fullmatch(r"[0-9a-f]{4}:[0-9a-f]{4}", usb_id):
            for info in find_usb_printers():
                if info.usb_id == usb_id:
                    return info
            raise PrinterError("The USB printer isn't plugged in or is switched off.")
    raise ValueError(f"Not an Inkless printer address: {uri}")
