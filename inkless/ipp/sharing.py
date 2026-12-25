"""Sharing one printer with the local network, for phones and other computers.

Off until the user turns it on, because everyone on the network can then
print. So this server knows a single printer, answers only to addresses of
local networks, keeps each client's prints to itself, and has tight limits.

What phones need, beyond what CUPS needs:

* iPhones and Macs (AirPrint) send Apple raster, "image/urf".
* Android only offers paper sizes from its own list. For a roll printer those
  are the ones that fit the roll and are also in ``media-supported``. The only
  such size is a 54 x 86 mm card, which happens to suit a 58 mm roll.
"""

from __future__ import annotations

import ipaddress
import json
import os
import socket
import sys
import threading
from collections import Counter
from dataclasses import asdict, dataclass, replace
from typing import BinaryIO

from ..core import service
from ..core.config import config_dir
from ..core.paper import PAPERS, Paper, get_paper
from ..core.transport import PrinterError, PrinterInfo
from ..driver import ppd
from ..driver.filter import PageOptions, ink_box
from ..driver.raster import Page
from ..driver.uri import printer_for, uri_for
from . import SHARE_PORT, discovery
from .printer import (
    AUTO, JPEG, PNG, RASTER, Job, Limits, Printer, any_length, convert_document, media_col,
    media_name, media_size, side_margin,
)
from .protocol import BEGIN_COLLECTION, INTEGER, KEYWORD, NAME, TEXT, Attribute, attr
from .server import Handler, IppServer

PATH = "/ipp/print"  # where phones look when an address is typed in by hand
URF = "image/urf"
CARD_NAME, CARD_MM = "om_card_54x86mm", (54, 86)

MAX_JOB_MM = 3000  # of paper, for one copy
MAX_CONNECTIONS, MAX_CONNECTIONS_PER_CLIENT = 32, 8


# ---------------------------------------------------------------- settings


@dataclass(frozen=True)
class Share:
    """The shared printer, in ~/.config/inkless/share.json."""

    device: str  # inkless://...
    name: str
    paper: str

    @property
    def title(self) -> str:
        """What people see in their print dialog."""
        title = f"{self.name} @ {socket.gethostname().partition('.')[0]}"
        return title.encode()[:63].decode(errors="ignore")  # the limit for DNS names


def _path() -> str:
    return os.path.join(config_dir(), "share.json")


def load() -> Share | None:
    try:
        with open(_path(), encoding="utf-8") as fh:
            stored = json.load(fh)
        share = Share(*(str(stored[key]) for key in ("device", "name", "paper")))
        try:
            printer_for(share.device)
        except PrinterError:
            pass  # a USB printer that's unplugged right now
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return share if share.paper in PAPERS else None


def _share_for(info: PrinterInfo, paper_id: str) -> Share:
    return Share(uri_for(info).partition("?")[0], info.name, get_paper(paper_id).id)


def is_shared(share: Share, info: PrinterInfo, paper_id: str) -> bool:
    try:
        wanted = _share_for(info, paper_id)
    except PrinterError:
        return False
    return (share.device, share.paper) == (wanted.device, wanted.paper)


def save(info: PrinterInfo, paper_id: str) -> Share:
    share = _share_for(info, paper_id)
    os.makedirs(config_dir(), exist_ok=True)
    tmp = _path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(asdict(share), fh, indent=2)
    os.replace(tmp, _path())
    return share


def turn_on(info: PrinterInfo, paper_id: str) -> Share:
    """Share ``info``, instead of whatever was shared before."""
    if not service.installed(service.SHARE):
        service.enable(service.SHARE)  # explains what's missing
    share = save(info, paper_id)
    service.enable(service.SHARE)
    service.restart(service.SHARE)
    return share


def turn_off() -> None:
    service.disable(service.SHARE)


def local_address() -> str | None:
    """This computer's address on the network, or None when it's offline."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            # Sends nothing; it only makes the system choose a route. The
            # address is one reserved for documentation.
            sock.connect(("192.0.2.1", 9))
            address = sock.getsockname()[0]
        except OSError:
            return None
    return address if ipaddress.ip_address(address).is_private else None


def firewall_command() -> str | None:
    """How to let the network reach us, if a firewall seems to be on."""
    try:
        with open("/etc/ufw/ufw.conf", encoding="utf-8") as fh:
            if any(line.strip().lower() == "enabled=yes" for line in fh):
                return f"sudo ufw allow {SHARE_PORT}/tcp"
    except OSError:
        pass
    if os.path.exists("/run/firewalld"):
        return (f"sudo firewall-cmd --permanent --add-service=mdns --add-port={SHARE_PORT}/tcp "
                "&& sudo firewall-cmd --reload")
    return None


# ------------------------------------------------------------------- pages


class _Fitter:
    """Fits the pages of one document to the paper, whatever their size.

    A letter-size page shrinks a lot on a 58 mm roll, so its blank margins go
    first. Later pages keep the scale of the first, unless they're wider.
    """

    def __init__(self) -> None:
        self._box: tuple[int, int] | None = None
        self._width = 0

    def __call__(self, page: Page, paper: Paper) -> Page:
        image, dots = page.image, paper.width_dots
        box = ink_box(image)
        if image.width <= dots or box is None:
            return page
        left = (image.width - dots) // 2
        roll = paper.mm(ppd.ROLL_WIDTH_MM[paper.id])
        if image.width <= roll + 4 and left <= box[0] and box[2] <= left + dots:
            return Page(image.crop((left, 0, left + dots, image.height)), ())
        start, end = box[0], box[2]
        if self._box and self._width == image.width:
            start, end = min(start, self._box[0]), max(end, self._box[1])
        self._box, self._width = (start, end), image.width
        return Page(image.crop((start, 0, end, image.height)), ())


# ----------------------------------------------------------------- printer


class SharedPrinter(Printer):
    limits = Limits(waiting=10, copies=5, page_bytes=32 * 1024 * 1024, pages=200)
    formats = (RASTER, URF, JPEG, PNG, AUTO)

    def __init__(self, share: Share) -> None:
        self.share = share
        paper = get_paper(share.paper)
        self.limits = replace(self.limits,
                              job_bytes=paper.width_dots // 8 * paper.mm(MAX_JOB_MM))
        super().__init__(paper, share.device, PATH)

    def convert(self, stream: BinaryIO, options: PageOptions) -> tuple[bytes, int]:
        return convert_document(stream, self.paper, options, self.limits, _Fitter())

    def submit(self, job: Job, data: bytes, pages: int) -> None:
        print(f"{job.client} sent job {job.id}: {pages} pages, {job.copies} copies",
              file=sys.stderr, flush=True)
        super().submit(job, data, pages)

    @property
    def urf(self) -> tuple[str, ...]:
        """AirPrint's summary: version, copies, 8-bit gray, resolution, and
        the ordinary input slot, media type, output bin and quality."""
        return ("V1.4", f"CP{self.limits.copies}", "W8", f"RS{self.paper.dpi}", "IS1", "MT1",
                "OB10", "PQ4")

    def attributes(self, uri: str) -> list[Attribute]:
        attributes = {a.name: a for a in super().attributes(uri)}

        def put(name: str, tag: int, *values) -> None:
            attributes[name] = attr(name, tag, *values)

        def add(name: str, value) -> None:
            old = attributes[name]
            attributes[name] = Attribute(name, old.tag, [value, *old.values])

        roll = ppd.ROLL_WIDTH_MM[self.paper.id]
        side, card_side = side_margin(self.paper, roll), side_margin(self.paper, CARD_MM[0])
        card = media_col(media_size(*CARD_MM), card_side)

        put("printer-name", NAME, self.share.title)
        put("printer-dns-sd-name", NAME, self.share.title)
        put("printer-info", TEXT, self.share.title)  # not the Bluetooth address
        put("printer-device-id", TEXT, f"MFG:Inkless;MDL:{self.paper.id} Thermal Printer;"
                                       "CMD:PWGRaster,AppleRaster,JPEG,PNG;")
        put("urf-supported", KEYWORD, *self.urf)
        put("media-ready", KEYWORD, CARD_NAME, media_name(roll, ppd.DEFAULT_LENGTH_MM))
        put("media-col-ready", BEGIN_COLLECTION, card, media_col(any_length(roll), side))
        put("media-left-margin-supported", INTEGER, *dict.fromkeys((card_side, side)))
        put("media-right-margin-supported", INTEGER, *dict.fromkeys((card_side, side)))
        add("media-supported", CARD_NAME)
        add("media-size-supported", media_size(*CARD_MM))
        add("media-col-database", card)
        return list(attributes.values())

    def announcement(self) -> dict[str, str]:
        """The TXT record of Apple's Bonjour Printing Specification."""
        values = {a.name: a.values for a in self.attributes(f"ipp://localhost{PATH}")}
        model = values["printer-make-and-model"][0]
        return {
            "txtvers": "1", "qtotal": "1", "rp": PATH.lstrip("/"), "ty": model,
            "product": f"({model})", "note": "", "priority": "50",
            "pdl": ",".join(f for f in self.formats if f != AUTO), "URF": ",".join(self.urf),
            "UUID": values["printer-uuid"][0].removeprefix("urn:uuid:"),
            "Color": "F", "Duplex": "F", "Copies": "T", "PaperMax": "<legal-A4",
            "kind": "document,receipt,roll",
        }


# ------------------------------------------------------------------ server


class _SharedHandler(Handler):
    timeout = 60  # phones may take a while between pages, but not forever


class SharedServer(IppServer):
    address = "0.0.0.0"  # IPv4 only: that's what Android insists on
    audience = "for devices on this network"
    handler = _SharedHandler

    def __init__(self, printer: SharedPrinter, port: int = SHARE_PORT) -> None:
        super().__init__(port)
        self._printer = printer
        self._connections: Counter[str] = Counter()

    def printer(self, path: str) -> Printer | None:
        return self._printer if path == PATH else None

    def answers_to(self, host: str) -> bool:
        """An address, or a name that only means something on this network."""
        host = host.removesuffix(".")
        try:
            return ipaddress.IPv4Address(host).is_private
        except ValueError:
            labels = host.split(".")
            return all(label.replace("-", "").isalnum() for label in labels) and (
                len(labels) == 1 or (len(labels) == 2 and labels[1] == "local"))

    def host_for(self, host: str) -> str:
        return host.removesuffix(".")

    def verify_request(self, request, client_address) -> bool:
        return ipaddress.ip_address(client_address[0]).is_private

    # One misbehaving device shouldn't keep the others from printing.

    def process_request(self, request, client_address) -> None:
        client = client_address[0]
        with self._lock:
            full = (self._connections.total() >= MAX_CONNECTIONS
                    or self._connections[client] >= MAX_CONNECTIONS_PER_CLIENT)
            if not full:
                self._connections[client] += 1
        if full:
            self.shutdown_request(request)
        else:
            super().process_request(request, client_address)

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self._lock:
                self._connections[client_address[0]] -= 1
                self._connections += Counter()  # forget the zeros


def serve(port: int = SHARE_PORT) -> int:
    from gi.repository import GLib

    share = load()
    if share is None:
        print("inkless: no printer is shared yet. Try: inkless share on", file=sys.stderr)
        return 1
    printer = SharedPrinter(share)
    try:
        server = SharedServer(printer, port)
    except OSError as exc:
        print(f"inkless: can't use port {port}: {exc.strerror}. Is Inkless already sharing?",
              file=sys.stderr)
        return 1
    print(f"Sharing “{share.title}” on port {server.server_port}  (Ctrl+C to stop)",
          file=sys.stderr, flush=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    announcer = discovery.Announcer(share.title, server.server_port, printer.announcement())
    announcer.start()
    try:
        GLib.MainLoop().run()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
    return 0
