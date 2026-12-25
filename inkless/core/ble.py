"""Printers on Bluetooth Low Energy.

Classic Bluetooth gives a printer a serial port. Low Energy has none, so
makers invented their own: a "characteristic" that takes a few bytes at a
time. BlueZ connects and writes for us, over D-Bus.

"Cat printers" also use Low Energy but have languages of their own: this
module connects to them, and cat.py does the talking.
"""

from __future__ import annotations

import os
import re
import select
import socket
import threading
import time
from typing import NamedTuple

from . import cat
from .escpos import PrinterStatus
from .transport import (
    PrinterBusy,
    PrinterError,
    PrinterInfo,
    Progress,
    Transport,
    bluez_objects,
    system_bus,
)

_BASE = "0000{}-0000-1000-8000-00805f9b34fb"
RECEIPT_SERVICE = _BASE.format("18f0")

# (service, characteristic that prints, characteristic that answers)
PORTS = (
    # MPT-II, Xprinter, POS-58 and most other no-name receipt printers
    (RECEIPT_SERVICE, _BASE.format("2af1"), _BASE.format("2af0")),
    # Microchip's serial port, in printers from Epson and others
    ("49535343-fe7d-4ae5-8fa9-9fafd205e455", "49535343-8841-43f4-a8d4-ecbe34729bb3",
     "49535343-1e4d-4bd9-ba61-23c647249616"),
    ("e7810a71-73ae-499d-8c15-faa9aef0c3f2", "bef8d6c9-9c21-4c9e-b632-bd58c1009f9f",
     "bef8d6c9-9c21-4c9e-b632-bd58c1009f9f"),
    (_BASE.format("ff00"), _BASE.format("ff02"), _BASE.format("ff01")),
)
# Cats announce themselves with either one.
CAT_SERVICES = (_BASE.format("ae30"), _BASE.format("af30"))
CAT_WRITER, CAT_ANSWERS, CAT_PICTURE = map(_BASE.format, ("ae01", "ae02", "ae03"))

_NAME = re.compile(r"^(mpt|mtp|pos|xp|rpp)-|thermal|receipt|^bluetooth ?printer|^printer\d", re.I)

FIND_SECONDS, CONNECT_SECONDS, RESOLVE_SECONDS, WRITE_SECONDS = 10, 20, 15, 10
LOCK_NAME = "\0inkless-ble-"  # the zero means it isn't a file
MAX_WRITE = 200  # bytes; printers have small buffers, whatever they negotiate


class Port(NamedTuple):
    """A characteristic we write to."""

    path: str
    write_type: str
    limit: int  # bytes at a time


def looks_like_cat(props: dict) -> bool:
    """Whether a device seen over Bluetooth seems to be a cat printer. Their
    service is also in a few other gadgets, so cat.meet() makes sure."""
    services = {str(u).lower() for u in props.get("UUIDs", [])}
    if RECEIPT_SERVICE in services:
        return False
    if not services.isdisjoint(CAT_SERVICES):
        return True
    # Only classic Bluetooth has a class, and then the name could be anything's.
    return not props.get("Class") and cat.known_name(props.get("Alias") or props.get("Name") or "")


def looks_like_printer(props: dict) -> bool:
    """Whether a device seen over Low Energy is a receipt printer. Only the
    first service is used for nothing but printers, so otherwise the name
    decides."""
    services = {str(u).lower() for u in props.get("UUIDs", [])}
    name = props.get("Alias") or props.get("Name") or ""
    return RECEIPT_SERVICE in services or bool(_NAME.search(name))


def _error(exc, name: str) -> PrinterError:
    text = str(exc)
    if "NotAuthorized" in text or "NotPermitted" in text or "Authentication" in text:
        return PrinterError(f"{name} refused the connection. Try pairing it in your Bluetooth "
                            "settings (the PIN is usually 0000 or 1234).")
    if "NotReady" in text:
        return PrinterError("Bluetooth is switched off or unavailable.")
    if "InProgress" in text:
        return PrinterBusy("Another program is using the printer right now.")
    return _unreachable(name)


def _unreachable(name: str) -> PrinterError:
    return PrinterError(f"Couldn't reach {name} over Bluetooth. Check that it's switched on, "
                        "nearby, and not connected to another device such as your phone.")


class BleTransport(Transport):
    bytes_per_second = 10_000

    def __init__(self, info: PrinterInfo):
        super().__init__(info)
        self._lock: socket.socket | None = None
        self._device: str | None = None
        self._port = Port("", "request", 20)
        self._picture_port: Port | None = None  # cats only
        self._cat: cat.CatPrinter | None = None
        self._answers: int | None = None  # a socket with what the printer says
        self._hang_up = False

    # ------------------------------------------------------------- D-Bus

    def _call(self, path: str, interface: str, method: str, args=None, seconds: float = 5):
        from gi.repository import Gio

        return system_bus().call_sync("org.bluez", path, interface, method, args, None,
                                      Gio.DBusCallFlags.NONE, int(seconds * 1000), None)

    def _find(self) -> tuple[str, dict] | None:
        for path, interfaces in bluez_objects().items():
            props = interfaces.get("org.bluez.Device1")
            if props and props.get("Address", "").upper() == self.info.address.upper():
                return path, props
        return None

    def _search(self) -> tuple[str, dict]:
        """BlueZ forgets devices it hasn't seen for a while, and can only
        connect to ones it knows."""
        from gi.repository import GLib

        found = self._find()
        if found:
            return found
        adapter = next((path for path, interfaces in sorted(bluez_objects().items())
                        if "org.bluez.Adapter1" in interfaces), None)
        if adapter is None:
            raise PrinterError("No Bluetooth adapter found.")
        started = False
        try:
            self._call(adapter, "org.bluez.Adapter1", "StartDiscovery")
            started = True
        except GLib.Error as exc:
            if "InProgress" not in str(exc):
                raise
        try:
            deadline = time.monotonic() + FIND_SECONDS
            while time.monotonic() < deadline:
                time.sleep(0.3)
                if found := self._find():
                    return found
        finally:
            if started:
                try:
                    self._call(adapter, "org.bluez.Adapter1", "StopDiscovery")
                except GLib.Error:
                    pass
        raise _unreachable(self.info.name)

    # -------------------------------------------------------- connecting

    def open(self) -> None:
        from gi.repository import GLib

        self._take_turn()
        try:
            self._device, props = self._search()
            if not props.get("Connected"):
                self._connect()
            self._choose_port(self._wait_for_services())
        except GLib.Error as exc:
            self.close()
            raise _error(exc, self.info.name) from None
        except BaseException:
            self.close()
            raise

    def _take_turn(self) -> None:
        """Low Energy lets several programs write at once, which would mix
        their prints. The kernel frees this name when a program ends."""
        self._lock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self._lock.bind(LOCK_NAME + self.info.address.upper())
        except OSError:
            self._lock.close()
            self._lock = None
            raise PrinterBusy("Another program is using the printer right now.") from None

    def _connect(self) -> None:
        from gi.repository import GLib

        self._hang_up = True
        try:  # for printers that also have classic Bluetooth; recent BlueZ only
            self._call(self._device, "org.freedesktop.DBus.Properties", "Set", GLib.Variant(
                "(ssv)", ("org.bluez.Device1", "PreferredBearer", GLib.Variant("s", "le"))))
        except GLib.Error:
            pass
        try:
            self._call(self._device, "org.bluez.Device1", "Connect", seconds=CONNECT_SECONDS)
        except GLib.Error as exc:
            if "AlreadyConnected" not in str(exc):
                raise

    def _wait_for_services(self) -> dict[tuple[str, str], tuple[str, dict]]:
        """The printer's characteristics, by their service and their own ID."""
        deadline = time.monotonic() + RESOLVE_SECONDS
        while True:
            objects = bluez_objects()
            device = objects.get(self._device, {}).get("org.bluez.Device1", {})
            if device.get("Connected") and device.get("ServicesResolved"):
                break
            if not device.get("Connected") or time.monotonic() > deadline:
                raise _unreachable(self.info.name)
            time.sleep(0.1)
        found = {}
        for path, interfaces in objects.items():
            props = interfaces.get("org.bluez.GattCharacteristic1")
            if props and path.startswith(self._device + "/"):
                service = objects.get(props["Service"], {}).get("org.bluez.GattService1", {})
                found[str(service.get("UUID")).lower(), props["UUID"].lower()] = path, props
        return found

    def _choose_port(self, characteristics: dict[tuple[str, str], tuple[str, dict]]) -> None:
        def port(service: str, writer: str) -> Port | None:
            path, props = characteristics.get((service, writer), ("", {}))
            flags = props.get("Flags", [])
            if "write" not in flags and "write-without-response" not in flags:
                return None
            # With "request" the printer confirms every piece, so none get lost.
            return Port(path, "request" if "write" in flags else "command",
                        max(20, min(int(props.get("MTU", 23)) - 3, MAX_WRITE)))

        def listen(service: str, answers: str) -> None:
            path, props = characteristics.get((service, answers), ("", {}))
            if "notify" in props.get("Flags", []):
                self._listen(path)

        if not any(service == RECEIPT_SERVICE for service, _ in characteristics):
            for service in CAT_SERVICES:
                if found := port(service, CAT_WRITER):
                    self._port, self._picture_port = found, port(service, CAT_PICTURE)
                    listen(service, CAT_ANSWERS)
                    self._cat = cat.meet(self, self._picture_port is not None)
                    if self._cat:
                        return
                    self._stop_listening()
        for service, writer, answers in PORTS:
            if found := port(service, writer):
                self._port, self.chunk_size = found, found.limit
                listen(service, answers)
                return
        raise PrinterError(f"{self.info.name} doesn't offer a way to print that Inkless knows.")

    def _listen(self, path: str) -> None:
        from gi.repository import Gio, GLib

        try:
            reply, handles = system_bus().call_with_unix_fd_list_sync(
                "org.bluez", path, "org.bluez.GattCharacteristic1", "AcquireNotify",
                GLib.Variant("(a{sv})", ({},)), None, Gio.DBusCallFlags.NONE, 5000, None, None)
            self._answers = handles.get(reply.unpack()[0])
        except GLib.Error:
            pass  # then it can't tell us its status, but still prints

    def _stop_listening(self) -> None:
        if self._answers is not None:
            os.close(self._answers)
            self._answers = None

    def close(self) -> None:
        from gi.repository import GLib

        self._stop_listening()
        self._cat = None
        if self._hang_up and self._device:  # so that a phone can have it again
            try:
                self._call(self._device, "org.bluez.Device1", "Disconnect")
            except GLib.Error:
                pass
        self._hang_up = False
        if self._lock is not None:
            self._lock.close()
            self._lock = None

    # ------------------------------------------------------------ talking

    def write(self, data: bytes, progress: Progress | None = None,
              cancel: threading.Event | None = None) -> None:
        (self._cat or super()).write(data, progress, cancel)

    def query_status(self) -> PrinterStatus | None:
        return (self._cat or super()).query_status()

    @property
    def hears_answers(self) -> bool:
        return self._answers is not None

    @property
    def write_limit(self) -> int:
        """How much fits in one write, on every channel."""
        return min(port.limit for port in (self._port, self._picture_port) if port)

    def send(self, data: bytes, *, picture: bool = False) -> None:
        """For cat.py: write ``data`` as it is, in pieces if it's too long."""
        port = self._picture_port if picture else self._port
        for start in range(0, len(data), port.limit):
            self._write_to(port, data[start:start + port.limit])

    def _write_chunk(self, chunk: bytes) -> None:
        self._write_to(self._port, chunk)

    def _write_to(self, port: Port, chunk: bytes) -> None:
        from gi.repository import GLib

        value = GLib.Variant.new_from_bytes(GLib.VariantType("ay"), GLib.Bytes.new(chunk), True)
        options = GLib.Variant("a{sv}", {"type": GLib.Variant("s", port.write_type)})
        try:
            self._call(port.path, "org.bluez.GattCharacteristic1", "WriteValue",
                       GLib.Variant.new_tuple(value, options), WRITE_SECONDS)
        except GLib.Error as exc:
            raise _error(exc, self.info.name) from None

    def read(self, size: int, timeout: float) -> bytes:
        if self._answers is None:
            return b""
        ready, _, _ = select.select([self._answers], [], [], timeout)
        if not ready:
            return b""
        try:
            data = os.read(self._answers, 512)[:size]
        except OSError:
            data = b""
        if not data:
            raise PrinterError(f"Lost the connection to {self.info.name}. Check that it's still "
                               "switched on and nearby.")
        return data

    def drain(self) -> None:
        time.sleep(0.5)  # for what the printer hasn't put on paper yet
