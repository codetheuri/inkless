"""The "inkless" CUPS backend: delivers jobs over USB or Bluetooth.

Usage (by CUPS):
    inkless                                        list printers
    inkless job user title copies options [file]   send a job to $DEVICE_URI

Exit codes and the STATE:/INFO: messages are described in backend(7).
"""

from __future__ import annotations

import os
import signal
import sys
import time

from ..core.escpos import PrinterStatus
from ..core.paper import get_paper
from ..core.transport import (
    PrinterError,
    PrinterInfo,
    Transport,
    find_bluetooth_printers,
    find_usb_printers,
    open_transport,
)
from .ppd import device_id
from .uri import printer_for, uri_for

OK, FAILED, STOP = 0, 1, 4  # CUPS_BACKEND_*
RETRY_SECONDS = 5


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def list_devices() -> int:
    printers = [p for p in find_usb_printers() if p.thermal]
    try:
        printers += find_bluetooth_printers()  # known ones only; no slow scan
    except Exception as exc:  # discovery must never break "Add Printer"
        log(f"DEBUG: Inkless Bluetooth: {exc}")
    for info in printers:
        try:
            uri = uri_for(info)
        except PrinterError:
            continue
        name = info.name.replace('"', "'")
        model = "Inkless 58mm Thermal Printer"
        print(f'direct {uri} "{model}" "{name} ({info.connection}, Inkless)" '
              f'"{device_id(get_paper(None))}" ""')
    return OK


class Reasons:
    """Keeps CUPS's printer-state-reasons in step with reality."""

    def __init__(self) -> None:
        self.active: set[str] = set()

    def set(self, *reasons: str) -> None:
        wanted = set(reasons)
        for reason in sorted(self.active - wanted):
            log(f"STATE: -{reason}")
        for reason in sorted(wanted - self.active):
            log(f"STATE: +{reason}")
        self.active = wanted


def _problem(status: PrinterStatus) -> str:
    if status.paper_out:
        return "media-empty-error"
    if status.cover_open:
        return "cover-open-error"
    return "other-error"


def connect(uri: str, reasons: Reasons, sleep=time.sleep) -> tuple[PrinterInfo, Transport]:
    """Wait until the printer is reachable and ready to print.

    A receipt printer that is off, out of paper or busy with a phone is
    normal. The job waits instead of failing, and CUPS shows the reason.
    """
    last = None
    while True:
        transport = None
        try:
            info = printer_for(uri)
            transport = open_transport(info)
            transport.open()
            status = transport.query_status()
            if status is None or status.ready:
                reasons.set()
                return info, transport
            message, reason = f"{info.name}: {status.summary}", _problem(status)
        except PrinterError as exc:
            message, reason = str(exc), "offline-report"
        if transport is not None:
            transport.close()
        reasons.set(reason)
        if message != last:
            log(f"INFO: Waiting for the printer. {message}")
            last = message
        sleep(RETRY_SECONDS)


def send_job(uri: str, data: bytes, copies: int = 1) -> int:
    reasons = Reasons()
    try:
        printer_for(uri)
    except ValueError as exc:
        log(f"ERROR: {exc}")
        return STOP
    except PrinterError:
        pass  # not plugged in yet; connect() waits for it
    if not data:
        return OK

    info, transport = connect(uri, reasons)
    try:
        log(f"INFO: Printing on {info.name} ({info.connection})…")
        for _ in range(copies):
            transport.write(data)
    except PrinterError as exc:
        log(f"ERROR: {exc}")
        return FAILED
    finally:
        transport.close()
    log("INFO: Printed.")
    return OK


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv if argv is None else argv
    if len(argv) == 1:
        return list_devices()
    if len(argv) not in (6, 7):
        log("Usage: inkless job-id user title copies options [file]")
        return FAILED
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(OK))  # job cancelled
    # When a file is given nothing has made the copies yet; with a stream,
    # the filters already did.
    if len(argv) == 7:
        with open(argv[6], "rb") as fh:
            data = fh.read()
        copies = max(1, int(argv[4])) if argv[4].isdigit() else 1
    else:
        data, copies = sys.stdin.buffer.read(), 1
    return send_job(os.environ.get("DEVICE_URI", argv[0]), data, copies)
