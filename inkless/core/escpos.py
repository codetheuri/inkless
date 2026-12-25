"""ESC/POS command encoding.

Inkless uses a small, widely supported subset of ESC/POS: every page is sent
as a raster bitmap (``GS v 0``). That way the paper looks exactly like the
preview on every printer, and any font, language or emoji works, because the
printer never has to draw text itself.
"""

from __future__ import annotations

from dataclasses import dataclass

from PIL import Image

ESC = b"\x1b"
GS = b"\x1d"
DLE = b"\x10"
EOT = b"\x04"

INITIALIZE = ESC + b"@"

# Pillow packs 1-bit images with 1 = white; ESC/POS expects 1 = black (burn).
_INVERT = bytes(255 - i for i in range(256))

# Tall images are split into bands; cheap printers have small receive buffers.
DEFAULT_BAND_HEIGHT = 128


def to_bitmap(image: Image.Image) -> Image.Image:
    """Return a 1-bit copy of ``image`` whose width is a multiple of 8.

    The image is expected to be black and white already (rendering and
    dithering happen earlier); anything else is thresholded at 50 %.
    """
    if image.mode != "1":
        image = image.convert("L").convert("1", dither=Image.Dither.NONE)
    width, height = image.size
    if width % 8:
        padded = Image.new("1", (width + 8 - width % 8, height), 1)
        padded.paste(image, (0, 0))
        image = padded
    return image


def raster(image: Image.Image, band_height: int = DEFAULT_BAND_HEIGHT) -> bytes:
    """Encode an image as one or more ``GS v 0`` raster commands."""
    bitmap = to_bitmap(image)
    width, height = bitmap.size
    bytes_per_row = width // 8
    out = bytearray()
    for top in range(0, height, band_height):
        band = bitmap.crop((0, top, width, min(top + band_height, height)))
        rows = band.height
        out += GS + b"v0" + bytes(
            (0, bytes_per_row & 0xFF, bytes_per_row >> 8, rows & 0xFF, rows >> 8)
        )
        out += band.tobytes().translate(_INVERT)
    return bytes(out)


def feed(dots: int) -> bytes:
    """Feed the paper forward by ``dots`` (``ESC J``, max 255 per command)."""
    out = bytearray()
    dots = max(0, int(dots))
    while dots > 0:
        step = min(dots, 255)
        out += ESC + b"J" + bytes((step,))
        dots -= step
    return bytes(out)


def cut() -> bytes:
    """Partial cut, for printers that have a cutter."""
    return GS + b"V\x01"


def status_query(kind: int) -> bytes:
    """Real-time status request (``DLE EOT n``)."""
    return DLE + EOT + bytes((kind,))


def encode_job(
    image: Image.Image,
    *,
    feed_dots: int = 0,
    cut_paper: bool = False,
    band_height: int = DEFAULT_BAND_HEIGHT,
) -> bytes:
    """Everything needed to print one image, ready to send to the printer."""
    data = INITIALIZE + raster(image, band_height) + feed(feed_dots)
    if cut_paper:
        data += cut()
    return data


@dataclass(frozen=True)
class PrinterStatus:
    online: bool = True
    cover_open: bool = False
    paper_out: bool = False
    paper_low: bool = False
    error: bool = False
    overheated: bool = False
    battery_low: bool = False

    @property
    def ready(self) -> bool:
        return self.online and not (self.cover_open or self.paper_out or self.overheated
                                    or self.error)

    @property
    def summary(self) -> str:
        if self.paper_out:
            return "Out of paper"
        if self.cover_open:
            return "Cover open"
        if self.overheated:
            return "Too hot, let it cool down"
        if self.battery_low:
            return "Battery low"
        if self.error:
            return "Printer error"
        if not self.online:
            return "Offline"
        if self.paper_low:
            return "Paper running low"
        return "Ready"


def _valid(byte: int | None) -> bool:
    # Every status reply has bits 1 and 4 set and bits 0 and 7 clear.
    return byte is not None and (byte & 0x93) == 0x12


def parse_status(
    printer: int | None, offline: int | None = None, paper: int | None = None
) -> PrinterStatus | None:
    """Decode replies to ``DLE EOT 1``, ``2`` and ``4``.

    Returns ``None`` when the printer did not answer sensibly; many cheap
    printers only answer some of these queries.
    """
    if not _valid(printer):
        return None
    cover_open = paper_stop = error = False
    if _valid(offline):
        cover_open = bool(offline & 0x04)
        paper_stop = bool(offline & 0x20)
        error = bool(offline & 0x40)
    paper_low = paper_end = False
    if _valid(paper):
        paper_low = bool(paper & 0x0C)
        paper_end = bool(paper & 0x60)
    return PrinterStatus(
        online=not (printer & 0x08),
        cover_open=cover_open,
        paper_out=paper_end or paper_stop,
        paper_low=paper_low,
        error=error,
    )
