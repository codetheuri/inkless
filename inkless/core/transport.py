"""Finding printers and sending bytes to them, over USB or Bluetooth.

USB: the kernel's ``usblp`` driver exposes every USB printer as
``/dev/usb/lpN``. No vendor driver is needed; we write ESC/POS bytes to it.

Bluetooth: most thermal printers offer the classic Serial Port Profile
(RFCOMM), which Python's standard ``socket`` module speaks directly. Many
don't even need pairing. Printers with only Low Energy are in ble.py.
"""

from __future__ import annotations

import errno
import fcntl
import glob
import os
import re
import select
import socket
import struct
import termios
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass

from .escpos import PrinterStatus, parse_status, status_query
from .tuning import slowdown

SPP_UUID = "00001101-0000-1000-8000-00805f9b34fb"
MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$")

# USB IDs we have tested. Any USB printer-class device still works; this
# only helps label and sort the list.
KNOWN_USB = {
    (0x0483, 0x5840): "58 mm thermal printer",
}
_THERMAL_NAME = re.compile(r"pos|thermal|receipt|58|80|mpt|^mp\d", re.IGNORECASE)

Progress = Callable[[int, int], None]


class PrinterError(Exception):
    """A problem talking to a printer, explained in plain words."""


class Cancelled(PrinterError):
    pass


class PrinterBusy(PrinterError):
    """Another program on this computer is connected to the printer."""


@dataclass(frozen=True)
class PrinterInfo:
    kind: str  # "usb", "bluetooth" (classic) or "ble" (Low Energy)
    address: str  # "/dev/usb/lp0" or "AA:BB:CC:DD:EE:FF"
    name: str
    detail: str = ""
    accessible: bool = True
    thermal: bool = True
    usb_id: str = ""  # "0483:5840"; lpN numbers change, this doesn't
    cat: bool = False  # doesn't speak ESC/POS; see cat.py

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.address}"

    @property
    def connection(self) -> str:
        return "USB" if self.kind == "usb" else "Bluetooth"

    @property
    def wireless(self) -> bool:
        return self.kind != "usb"

    def to_dict(self) -> dict:
        data = asdict(self)
        data.pop("accessible", None)
        return data

    @classmethod
    def from_dict(cls, data: dict) -> PrinterInfo | None:
        try:
            return cls(
                kind=str(data["kind"]),
                address=str(data["address"]),
                name=str(data.get("name") or data["address"]),
                detail=str(data.get("detail", "")),
                thermal=bool(data.get("thermal", True)),
                usb_id=str(data.get("usb_id", "")),
                cat=bool(data.get("cat", False)),
            )
        except (KeyError, TypeError):
            return None


# ------------------------------------------------------------------ USB


def _read_attr(directory: str, name: str) -> str:
    try:
        with open(os.path.join(directory, name), encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def find_usb_printers() -> list[PrinterInfo]:
    printers = []
    for node in sorted(glob.glob("/sys/class/usbmisc/lp*")):
        lp = os.path.basename(node)
        dev = f"/dev/usb/{lp}"
        if not os.path.exists(dev):
            continue
        usb_dir = os.path.dirname(os.path.realpath(os.path.join(node, "device")))
        try:
            vid = int(_read_attr(usb_dir, "idVendor") or "0", 16)
            pid = int(_read_attr(usb_dir, "idProduct") or "0", 16)
        except ValueError:
            vid = pid = 0
        maker = _read_attr(usb_dir, "manufacturer")
        product = _read_attr(usb_dir, "product")
        name = product or KNOWN_USB.get((vid, pid)) or "USB printer"
        if maker and maker.lower() not in name.lower():
            name = f"{maker} {name}"
        printers.append(
            PrinterInfo(
                kind="usb",
                address=dev,
                name=name,
                detail=f"{dev} · {vid:04x}:{pid:04x}",
                accessible=os.access(dev, os.W_OK),
                thermal=(vid, pid) in KNOWN_USB or bool(_THERMAL_NAME.search(product)),
                usb_id=f"{vid:04x}:{pid:04x}",
            )
        )
    printers.sort(key=lambda p: not p.thermal)
    return printers


# ------------------------------------------------------------ Bluetooth


def system_bus():
    from gi.repository import Gio

    return Gio.bus_get_sync(Gio.BusType.SYSTEM, None)


def bluez_objects() -> dict:
    """Everything BlueZ knows: path -> interface -> properties."""
    from gi.repository import Gio

    reply = system_bus().call_sync(
        "org.bluez", "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects",
        None, None, Gio.DBusCallFlags.NONE, 3000, None,
    )
    return reply.unpack()[0]


def _looks_like_printer(props: dict) -> bool:
    if props.get("Icon") == "printer":
        return True
    cls = int(props.get("Class", 0) or 0)
    if (cls >> 8) & 0x1F == 0x06 and cls & 0x80:  # imaging device, printer
        return True
    name = props.get("Alias") or props.get("Name") or ""
    has_spp = SPP_UUID in [u.lower() for u in props.get("UUIDs", [])]
    return has_spp and bool(re.search(r"print|pos|thermal|receipt|mpt|^mp\d", name, re.I))


def bluetooth_info(kind: str, address: str, name: str, cat: bool = False) -> PrinterInfo:
    label = "Cat printer" if cat else "Bluetooth LE" if kind == "ble" else "Bluetooth"
    return PrinterInfo(kind, address, name, f"{label} · {address}", cat=cat)


def _bluetooth_printers_from(objects: dict) -> list[PrinterInfo]:
    from . import ble

    found = []
    for _path, interfaces in objects.items():
        props = interfaces.get("org.bluez.Device1")
        if not props:
            continue
        # Classic is faster, so it wins for printers that have both.
        services = [u.lower() for u in props.get("UUIDs", [])]
        classic = props.get("Class") or SPP_UUID in services
        cat = ble.looks_like_cat(props)
        if cat:
            kind = "ble"
        elif _looks_like_printer(props) or (classic and ble.RECEIPT_SERVICE in services):
            kind = "bluetooth"
        elif not classic and ble.looks_like_printer(props):
            kind = "ble"
        else:
            continue
        address = props.get("Address", "")
        name = props.get("Alias") or props.get("Name") or address
        found.append(bluetooth_info(kind, address, name, cat))
    return found


def merge_bluetooth(known: list[PrinterInfo], found: list[PrinterInfo]) -> list[PrinterInfo]:
    """``known`` with ``found`` added or updated. A printer with both kinds of
    Bluetooth is sometimes seen over Low Energy first; that never replaces
    the classic connection, except for cat printers."""
    merged = {p.address: p for p in known}
    for info in found:
        old = merged.get(info.address)
        if old is None or info.cat or not (old.kind == "bluetooth" and info.kind == "ble"):
            merged[info.address] = info
    return list(merged.values())


def bluetooth_adapter_path() -> str | None:
    try:
        objects = bluez_objects()
    except Exception:
        return None
    for path, interfaces in sorted(objects.items()):
        if "org.bluez.Adapter1" in interfaces:
            return path
    return None


def find_bluetooth_printers(
    scan_seconds: float = 0,
    on_found: Callable[[list[PrinterInfo]], None] | None = None,
    cancel: threading.Event | None = None,
) -> list[PrinterInfo]:
    """Printers BlueZ knows about; with ``scan_seconds``, search for more.

    Raises PrinterError if Bluetooth is unavailable or switched off.
    """
    from gi.repository import Gio, GLib

    try:
        objects = bluez_objects()
    except Exception:
        raise PrinterError("Bluetooth isn't available on this computer.") from None
    adapter = None
    for path, interfaces in sorted(objects.items()):
        if "org.bluez.Adapter1" in interfaces:
            adapter = (path, interfaces["org.bluez.Adapter1"])
            break
    if adapter is None:
        raise PrinterError("No Bluetooth adapter found.")
    if not adapter[1].get("Powered", False):
        raise PrinterError("Bluetooth is switched off. Turn it on, then try again.")

    if scan_seconds <= 0:
        return _bluetooth_printers_from(objects)

    bus = system_bus()

    def call(method: str, args=None) -> None:
        bus.call_sync("org.bluez", adapter[0], "org.bluez.Adapter1", method, args,
                      None, Gio.DBusCallFlags.NONE, 5000, None)

    try:
        call("SetDiscoveryFilter",
             GLib.Variant("(a{sv})", ({"Transport": GLib.Variant("s", "auto")},)))
    except GLib.Error:
        pass
    started = False
    try:
        call("StartDiscovery")
        started = True
    except GLib.Error as exc:
        if "InProgress" not in str(exc):
            raise PrinterError(f"Couldn't start a Bluetooth search: {exc.message}") from None

    found: list[PrinterInfo] = []
    deadline = time.monotonic() + scan_seconds
    try:
        while time.monotonic() < deadline:
            if cancel is not None and cancel.wait(1.0):
                break
            if cancel is None:
                time.sleep(1.0)
            current = merge_bluetooth(found, _bluetooth_printers_from(bluez_objects()))
            if current != found:
                found = current
                if on_found:
                    on_found(found)
    finally:
        if started:
            try:
                call("StopDiscovery")
            except GLib.Error:
                pass
    return found


# ---------------------------------------------------------- transports


def _usb_error(exc: OSError, path: str) -> PrinterError:
    if exc.errno in (errno.EACCES, errno.EPERM):
        return PrinterError(
            f"No permission to use the printer at {path}. "
            "Use “Fix USB permissions” in Inkless (or run: inkless fix-permissions)."
        )
    if exc.errno in (errno.ENOENT, errno.ENODEV, errno.ENXIO):
        return PrinterError("The USB printer is not connected anymore.")
    if exc.errno == errno.ENOSPC:
        return PrinterError("The printer is out of paper.")
    if exc.errno == errno.EBUSY:
        return PrinterBusy("Another program is using the printer right now.")
    return PrinterError(f"USB printer error: {exc.strerror or exc}")


def _bluetooth_error(exc: OSError, name: str) -> PrinterError:
    if isinstance(exc, socket.timeout) or exc.errno in (
        errno.EHOSTDOWN, errno.EHOSTUNREACH, errno.ETIMEDOUT, errno.ECONNREFUSED,
        errno.ECONNRESET, errno.ECONNABORTED, errno.ENOENT,
    ):
        return PrinterError(
            f"Couldn't reach {name} over Bluetooth. Check that it's switched on, "
            "nearby, and not connected to another device such as your phone."
        )
    if exc.errno == errno.EBUSY:
        return PrinterBusy("Another program is using the printer right now.")
    if exc.errno in (errno.ENODEV, errno.ENETDOWN, errno.EADDRNOTAVAIL):
        return PrinterError("Bluetooth is switched off or unavailable.")
    if exc.errno in (errno.EACCES, errno.EPERM):
        return PrinterError(
            f"{name} refused the connection. Try pairing it in your Bluetooth settings "
            "(the PIN is usually 0000 or 1234)."
        )
    return PrinterError(f"Bluetooth error: {exc.strerror or exc}")


BUSY_SECONDS = 10


class Transport:
    """A connection to one printer. Use it as a context manager."""

    chunk_size = 4096
    bytes_per_second: float | None = None  # pacing; None = as fast as accepted

    def __init__(self, info: PrinterInfo):
        self.info = info

    def __enter__(self) -> Transport:
        # The app checks on the printer every few seconds, and other programs
        # print too, so a busy printer is usually free again in a moment.
        deadline = time.monotonic() + BUSY_SECONDS
        while True:
            try:
                self.open()
                return self
            except PrinterBusy:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.5)

    def __exit__(self, *exc) -> None:
        self.close()

    def open(self) -> None:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError

    def _write_chunk(self, chunk: bytes) -> None:
        raise NotImplementedError

    def read(self, size: int, timeout: float) -> bytes:
        raise NotImplementedError

    def drain(self) -> None:
        """Wait until queued bytes have left this computer."""

    def write(
        self,
        data: bytes,
        progress: Progress | None = None,
        cancel: threading.Event | None = None,
    ) -> None:
        total = len(data)
        sent = 0
        rate = self.bytes_per_second and self.bytes_per_second / slowdown(data)
        started = time.monotonic()
        if progress:
            progress(0, total)
        while sent < total:
            if cancel is not None and cancel.is_set():
                raise Cancelled("Printing was cancelled.")
            chunk = data[sent : sent + self.chunk_size]
            self._write_chunk(chunk)
            sent += len(chunk)
            if rate:
                ahead = sent / rate - (time.monotonic() - started)
                if ahead > 0:
                    time.sleep(ahead)
            if progress:
                progress(sent, total)
        self.drain()

    def query_status(self) -> PrinterStatus | None:
        """Ask the printer how it is doing. None if it doesn't say."""
        replies: list[int | None] = []
        for kind, wait in ((1, 1.0), (2, 0.4), (4, 0.4)):
            try:
                self._write_chunk(status_query(kind))
                reply = self.read(1, wait)
            except PrinterError:
                reply = b""
            replies.append(reply[0] if reply else None)
            if kind == 1 and not reply:
                return None
        return parse_status(*replies)


class UsbTransport(Transport):
    chunk_size = 4096

    def __init__(self, info: PrinterInfo):
        super().__init__(info)
        self.fd: int | None = None
        self.can_read = False

    def open(self) -> None:
        path = self.info.address
        try:
            self.fd = os.open(path, os.O_RDWR | os.O_CLOEXEC)
            self.can_read = True
        except PermissionError:
            try:
                self.fd = os.open(path, os.O_WRONLY | os.O_CLOEXEC)
            except OSError as exc:
                raise _usb_error(exc, path) from None
        except OSError as exc:
            raise _usb_error(exc, path) from None

    def close(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def _write_chunk(self, chunk: bytes) -> None:
        view = memoryview(chunk)
        while view:
            try:
                written = os.write(self.fd, view)
            except OSError as exc:
                raise _usb_error(exc, self.info.address) from None
            view = view[written:]

    def read(self, size: int, timeout: float) -> bytes:
        if not self.can_read:
            return b""
        ready, _, _ = select.select([self.fd], [], [], timeout)
        if not ready:
            return b""
        try:
            return os.read(self.fd, size)
        except OSError:
            return b""


class BluetoothTransport(Transport):
    # Cheap printers often have tiny buffers and no real flow control over
    # Bluetooth, so we send at roughly the speed the paper comes out.
    chunk_size = 512
    bytes_per_second = 16_000

    def __init__(self, info: PrinterInfo, channels: tuple[int, ...] = (1, 2, 3)):
        super().__init__(info)
        self.channels = channels
        self.sock: socket.socket | None = None

    def open(self) -> None:
        if not hasattr(socket, "AF_BLUETOOTH"):
            raise PrinterError("This Python was built without Bluetooth support.")
        last: OSError | None = None
        for channel in self.channels:
            sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
            sock.settimeout(12)
            try:
                sock.connect((self.info.address, channel))
            except OSError as exc:
                sock.close()
                last = exc
                # Only a refused channel is worth retrying on another number.
                if exc.errno != errno.ECONNREFUSED:
                    break
                continue
            self.sock = sock
            return
        raise _bluetooth_error(last or OSError("no channel"), self.info.name)

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            finally:
                self.sock = None

    def _write_chunk(self, chunk: bytes) -> None:
        try:
            self.sock.settimeout(20)
            self.sock.sendall(chunk)
        except OSError as exc:
            raise _bluetooth_error(exc, self.info.name) from None

    def read(self, size: int, timeout: float) -> bytes:
        try:
            self.sock.settimeout(timeout)
            return self.sock.recv(size)
        except (socket.timeout, OSError):
            return b""

    def drain(self) -> None:
        # Closing too early can drop the tail of a print. TIOCOUTQ reports
        # free space in the send buffer; when it equals the buffer size, all
        # bytes are gone.
        deadline = time.monotonic() + 10
        try:
            size = self.sock.getsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF)
            while time.monotonic() < deadline:
                buf = fcntl.ioctl(self.sock.fileno(), termios.TIOCOUTQ, b"\0\0\0\0")
                if struct.unpack("i", buf)[0] >= size:
                    break
                time.sleep(0.05)
        except OSError:
            time.sleep(1.0)
        time.sleep(0.3)


def open_transport(info: PrinterInfo) -> Transport:
    if info.kind == "usb":
        return UsbTransport(info)
    if info.kind == "bluetooth":
        return BluetoothTransport(info)
    if info.kind == "ble":
        from .ble import BleTransport

        return BleTransport(info)
    raise PrinterError(f"Unknown printer type: {info.kind}")


def send(
    info: PrinterInfo,
    data: bytes,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> None:
    send_parts(info, [data], progress, cancel)


def send_parts(
    info: PrinterInfo,
    parts: list[bytes],
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> None:
    """Send several pieces over one connection, each at the pace it needs."""
    total = sum(map(len, parts))
    before = 0

    def overall(sent: int, _total: int) -> None:
        progress(before + sent, total)

    with open_transport(info) as transport:
        for part in parts:
            transport.write(part, overall if progress else None, cancel)
            before += len(part)


def query_status(info: PrinterInfo) -> PrinterStatus | None:
    with open_transport(info) as transport:
        return transport.query_status()


# --------------------------------------------------- choosing a printer


def parse_printer_spec(spec: str, known: list[PrinterInfo]) -> PrinterInfo | None:
    """Understand what a user typed: "usb", "/dev/usb/lp0", "bt:AA:BB:...",
    "ble:AA:BB:..." for Low Energy, a Bluetooth address, or (part of) a name."""
    spec = spec.strip()
    lowered = spec.lower()
    if lowered == "usb":
        return next((p for p in known if p.kind == "usb"), None)
    if lowered in ("bt", "bluetooth"):
        return next((p for p in known if p.wireless), None)
    kind = "ble" if lowered.startswith("ble:") else "bluetooth"
    if lowered.startswith(("usb:", "bt:", "bluetooth:", "ble:")):
        spec = spec.split(":", 1)[1]
    if spec.startswith("/dev/"):
        match = next((p for p in known if p.address == spec), None)
        return match or PrinterInfo("usb", spec, os.path.basename(spec), spec,
                                    accessible=os.access(spec, os.W_OK))
    if MAC_RE.match(spec):
        address = spec.upper()
        match = next((p for p in known if p.address.upper() == address
                      and (kind == "bluetooth" or p.kind == kind)), None)
        return match or bluetooth_info(kind, address, address)
    return next((p for p in known if lowered in p.name.lower()), None)
