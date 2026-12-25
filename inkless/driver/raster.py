"""Reading CUPS raster, the page format CUPS hands to printer drivers.

A stream is a 4-byte sync word, then for every page a 1796-byte header and
the pixels. The layout is ``cups_page_header2_t`` in <cups/raster.h>.
"""

from __future__ import annotations

import struct
from collections.abc import Iterator
from dataclasses import dataclass
from typing import BinaryIO

from PIL import Image, ImageOps

HEADER_SIZE = 1796
MAX_DIMENSION = 100_000  # dots; anything larger is a corrupt header
MAX_PAGE_BYTES = 256 * 1024 * 1024

# sync word: (byte order, pixel data is run-length compressed)
_SYNC = {
    b"RaS3": (">", False),
    b"3SaR": ("<", False),
    b"RaS2": (">", True),
    b"2SaR": ("<", True),
}

# cups_cspace_t values we accept, by meaning of a zero sample.
_BLACK_IS_ZERO = {0, 18}  # W, sGray
_WHITE_IS_ZERO = {3}  # K
_RGB = {1, 19}  # RGB, sRGB


class RasterError(Exception):
    pass


@dataclass(frozen=True)
class Page:
    image: Image.Image  # grayscale, 0 = black
    integers: tuple[int, ...]  # cupsInteger0..15, set by our PPD options


def _read_exact(stream: BinaryIO, size: int) -> bytes:
    data = bytearray()
    while len(data) < size:
        chunk = stream.read(size - len(data))
        if not chunk:
            raise RasterError("The page data ended early.")
        data += chunk
    return bytes(data)


def _read_compressed(stream: BinaryIO, height: int, line_size: int, pixel_size: int,
                     blank: bytes) -> bytes:
    """Undo the PackBits-like compression of version 2 streams."""
    out = bytearray()
    while len(out) < height * line_size:
        repeat = _read_exact(stream, 1)[0] + 1
        line = bytearray()
        while len(line) < line_size:
            code = _read_exact(stream, 1)[0]
            if code == 128:  # the rest of the line is blank
                line += blank * (line_size - len(line))
            elif code < 128:
                line += _read_exact(stream, pixel_size) * (code + 1)
            else:
                line += _read_exact(stream, pixel_size * (257 - code))
        out += line[:line_size] * repeat
    return bytes(out[: height * line_size])


def read_pages(stream: BinaryIO) -> Iterator[Page]:
    sync = stream.read(4)
    if not sync:
        return  # an empty job
    if sync not in _SYNC:
        raise RasterError("This isn't CUPS raster data.")
    order, compressed = _SYNC[sync]

    while True:
        first = stream.read(1)
        if not first:
            return
        header = first + _read_exact(stream, HEADER_SIZE - 1)
        width, height = struct.unpack_from(order + "2I", header, 372)
        bits, line_size, _color_order, space = struct.unpack_from(order + "4I", header, 388)
        integers = struct.unpack_from(order + "16I", header, 452)

        if not (0 < width <= MAX_DIMENSION and 0 < height <= MAX_DIMENSION):
            raise RasterError(f"Unreasonable page size: {width}x{height} dots.")
        if space in _RGB and bits == 24:
            mode, raw = "RGB", "RGB"
        elif space in _BLACK_IS_ZERO | _WHITE_IS_ZERO and bits == 8:
            mode, raw = "L", "L"
        elif space in _BLACK_IS_ZERO | _WHITE_IS_ZERO and bits == 1:
            mode, raw = "1", "1"
        else:
            raise RasterError(f"Unsupported page format: color space {space}, {bits} bits.")
        if line_size < (width * bits + 7) // 8 or line_size > MAX_DIMENSION * 4:
            raise RasterError("The page header is inconsistent.")
        if height * line_size > MAX_PAGE_BYTES:
            raise RasterError("The page is too large.")

        if compressed:
            blank = b"\x00" if space in _WHITE_IS_ZERO else b"\xff"
            data = _read_compressed(stream, height, line_size, max(1, bits // 8), blank)
        else:
            data = _read_exact(stream, height * line_size)
        image = Image.frombytes(mode, (width, height), data, "raw", raw, line_size).convert("L")
        if space in _WHITE_IS_ZERO:
            image = ImageOps.invert(image)
        yield Page(image, integers)
