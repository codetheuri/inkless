"""rastertoinkless: the CUPS filter that turns pages into ESC/POS.

Usage (by CUPS): rastertoinkless job user title copies options [file]
Reads CUPS raster, writes printer bytes to stdout, reports to stderr.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from typing import BinaryIO

from PIL import Image, ImageOps

from ..core import escpos
from ..core.dither import dither
from ..core.paper import PAPERS, get_paper
from . import ppd
from .raster import Page, RasterError, read_pages

PAGE_GAP_MM = 3  # between pages whose blank edges were removed
BLANK_LEVEL = 247  # lighter than this counts as blank paper


def _choice(values, index: int):
    return values[index] if 0 <= index < len(values) else values[0]


def fit_width(image: Image.Image, dots: int) -> Image.Image:
    """Make the page exactly as wide as the print head."""
    if image.width > dots * 1.03:  # really wider: scale rather than lose content
        height = max(1, round(image.height * dots / image.width))
        return image.resize((dots, height), Image.Resampling.LANCZOS)
    if image.width == dots:
        return image
    canvas = Image.new("L", (dots, image.height), 255)
    canvas.paste(image, ((dots - image.width) // 2, 0))
    return canvas


def trim(image: Image.Image, mode: int) -> Image.Image | None:
    """Remove blank rows, so a short note doesn't use a page of paper."""
    if mode == ppd.TRIM_NONE:
        return image
    ink = ImageOps.invert(image).point([0] * (256 - BLANK_LEVEL) + [255] * BLANK_LEVEL)
    box = ink.getbbox()
    if box is None:
        return None
    return image.crop((0, box[1] if mode == ppd.TRIM_ALL else 0, image.width, box[3]))


def convert(pages: Iterator[Page], log=lambda message: None) -> Iterator[bytes]:
    paper = get_paper(None)
    yield escpos.INITIALIZE
    feed = cut = 0
    printed = False
    for number, page in enumerate(pages, 1):
        options = page.integers
        dots = options[ppd.SLOT_DOTS]
        if dots not in {p.width_dots for p in PAPERS.values()}:
            dots = paper.width_dots
        feed = paper.mm(_choice(ppd.FEED_MM, options[ppd.SLOT_FEED]))
        cut = options[ppd.SLOT_CUT]
        trimming = options[ppd.SLOT_TRIM]

        image = trim(fit_width(page.image, dots), trimming)
        if image is not None:
            if printed and cut != ppd.CUT_PAGE and trimming != ppd.TRIM_NONE:
                yield escpos.feed(paper.mm(PAGE_GAP_MM))
            mode = _choice(ppd.DITHER_CHOICES, options[ppd.SLOT_DITHER])
            yield escpos.raster(dither(image, mode))
            printed = True
            if cut == ppd.CUT_PAGE:
                yield escpos.feed(feed) + escpos.cut()
        log(f"PAGE: {number} 1")
    if printed and cut != ppd.CUT_PAGE:
        yield escpos.feed(feed)
        if cut == ppd.CUT_JOB:
            yield escpos.cut()


def run(source: BinaryIO, output: BinaryIO) -> int:
    def log(message: str) -> None:
        print(message, file=sys.stderr, flush=True)

    try:
        for chunk in convert(read_pages(source), log):
            output.write(chunk)
            output.flush()
    except RasterError as exc:
        log(f"ERROR: {exc}")
        return 1
    except BrokenPipeError:
        return 1  # the job was cancelled
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv if argv is None else argv
    if len(argv) not in (6, 7):
        print("Usage: rastertoinkless job user title copies options [file]", file=sys.stderr)
        return 1
    if len(argv) == 7:
        with open(argv[6], "rb") as source:
            return run(source, sys.stdout.buffer)
    return run(sys.stdin.buffer, sys.stdout.buffer)
