"""Reading pages: CUPS raster and its relatives.

CUPS hands its own raster format to printer drivers. A stream is a 4-byte sync
word, then for every page a 1796-byte header and the pixels. The layout is
``cups_page_header2_t`` in <cups/raster.h>. Its big-endian compressed variant
is the standard PWG raster.

Apple raster ("URF"), which iPhones and Macs send, compresses the same way but
has a 12-byte file header and 32-byte page headers.
"""

from __future__ import annotations

import io
import struct
from collections.abc import Iterator
from dataclasses import dataclass
from typing import BinaryIO

from PIL import Image, ImageOps

HEADER_SIZE = 1796
MAX_DIMENSION = 100_000  # dots; anything larger is a corrupt header
MAX_PAGE_BYTES = 256 * 1024 * 1024

APPLE_SYNC, APPLE_HEADER_SIZE = b"UNIR", 32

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
_APPLE_GRAY, _APPLE_RGB = {0, 4}, {1, 3, 5}  # sGray and W; sRGB, Adobe RGB and RGB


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


class _Raw(io.RawIOBase):
    """Lets BufferedReader read ahead in any stream with a read method."""

    def __init__(self, stream: BinaryIO) -> None:
        self._stream = stream

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        data = self._stream.read(len(buffer))
        buffer[:len(data)] = data
        return len(data)


def _read_compressed(stream: BinaryIO, height: int, line_size: int, pixel_size: int,
                     blank: bytes) -> bytes:
    """Undo the PackBits-like compression of version 2 streams."""
    read = stream.read  # called for every run of pixels, so it has to be quick
    out = bytearray()
    try:
        while len(out) < height * line_size:
            repeat = read(1)[0] + 1
            line = bytearray()
            while len(line) < line_size:
                code = read(1)[0]
                if code < 128:
                    line += read(pixel_size) * (code + 1)
                elif code > 128:
                    line += read(pixel_size * (257 - code))
                else:  # the rest of the line is blank
                    line += blank * (line_size - len(line))
            out += line[:line_size] * repeat
    except IndexError:
        raise RasterError("The page data ended early.") from None
    return bytes(out[: height * line_size])


def _check_size(width: int, height: int, line_size: int, max_bytes: int) -> None:
    if not (0 < width <= MAX_DIMENSION and 0 < height <= MAX_DIMENSION):
        raise RasterError(f"Unreasonable page size: {width}x{height} dots.")
    if height * line_size > max_bytes:
        raise RasterError("The page is too large.")


def _read_apple_pages(stream: BinaryIO, max_bytes: int) -> Iterator[Page]:
    """The pages after the sync word. The page count that follows it may be
    zero for "unknown", so the end of the stream is what counts."""
    if _read_exact(stream, 8)[:4] != b"AST\0":
        raise RasterError("This isn't Apple raster data.")
    while first := stream.read(1):
        header = first + _read_exact(stream, APPLE_HEADER_SIZE - 1)
        bits, space = header[0], header[1]
        width, height = struct.unpack_from(">2I", header, 12)
        if space in _APPLE_RGB and bits == 24:
            mode = "RGB"
        elif space in _APPLE_GRAY and bits == 8:
            mode = "L"
        else:
            raise RasterError(f"Unsupported page format: color space {space}, {bits} bits.")
        line_size = width * bits // 8
        _check_size(width, height, line_size, max_bytes)
        data = _read_compressed(stream, height, line_size, bits // 8, b"\xff")
        yield Page(Image.frombytes(mode, (width, height), data).convert("L"), ())


def read_pages(stream: BinaryIO, max_bytes: int = MAX_PAGE_BYTES) -> Iterator[Page]:
    """The pages of a stream; one that needs over ``max_bytes`` is refused.
    Reads ahead, so nothing else can follow the pages in the same stream."""
    stream = io.BufferedReader(_Raw(stream), 65536)
    sync = stream.read(4)
    if not sync:
        return  # an empty job
    if sync == APPLE_SYNC:
        yield from _read_apple_pages(stream, max_bytes)
        return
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

        _check_size(width, height, line_size, max_bytes)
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

        if compressed:
            blank = b"\x00" if space in _WHITE_IS_ZERO else b"\xff"
            data = _read_compressed(stream, height, line_size, max(1, bits // 8), blank)
        else:
            data = _read_exact(stream, height * line_size)
        image = Image.frombytes(mode, (width, height), data, "raw", raw, line_size).convert("L")
        if space in _WHITE_IS_ZERO:
            image = ImageOps.invert(image)
        yield Page(image, integers)
