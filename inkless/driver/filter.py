"""rastertoinkless: the CUPS filter that turns pages into ESC/POS.

Usage (by CUPS): rastertoinkless job user title copies options [file]
Reads CUPS raster, writes printer bytes to stdout, reports to stderr.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import BinaryIO

from PIL import Image, ImageOps

from ..core import escpos
from ..core.dither import dither
from ..core.paper import PAPERS, get_paper
from ..core.tuning import COMMANDS, DARKNESS, SPEED, Tuning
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


def ink_box(image: Image.Image) -> tuple[int, int, int, int] | None:
    """The part of the page that isn't blank."""
    ink = ImageOps.invert(image).point([0] * (256 - BLANK_LEVEL) + [255] * BLANK_LEVEL)
    return ink.getbbox()


def trim(image: Image.Image, mode: int) -> Image.Image | None:
    """Remove blank rows, so a short note doesn't use a page of paper."""
    if mode == ppd.TRIM_NONE:
        return image
    box = ink_box(image)
    if box is None:
        return None
    return image.crop((0, box[1] if mode == ppd.TRIM_ALL else 0, image.width, box[3]))


@dataclass(frozen=True)
class PageOptions:
    dots: int = get_paper(None).width_dots
    dither: str = ppd.DITHER_CHOICES[0]
    trim: int = ppd.TRIM_ALL
    feed_mm: float = ppd.FEED_MM[0]
    cut: int = ppd.CUT_NEVER
    tuning: Tuning = Tuning()


def options_from_ppd(page: Page) -> PageOptions:
    """The choices CUPS copied from our PPD into the page header."""
    values = page.integers
    dots = values[ppd.SLOT_DOTS]
    if dots not in {p.width_dots for p in PAPERS.values()}:
        dots = get_paper(None).width_dots
    return PageOptions(
        dots=dots,
        dither=_choice(ppd.DITHER_CHOICES, values[ppd.SLOT_DITHER]),
        trim=values[ppd.SLOT_TRIM],
        feed_mm=_choice(ppd.FEED_MM, values[ppd.SLOT_FEED]),
        cut=values[ppd.SLOT_CUT],
        tuning=Tuning(_choice(tuple(DARKNESS), values[ppd.SLOT_DARKNESS]),
                      _choice(tuple(SPEED), values[ppd.SLOT_SPEED]),
                      _choice(tuple(COMMANDS), values[ppd.SLOT_COMMANDS])),
    )


def convert(pages: Iterator[Page], log=lambda message: None,
            options_for: Callable[[Page], PageOptions] = options_from_ppd) -> Iterator[bytes]:
    paper = get_paper(None)  # only for its resolution
    yield escpos.INITIALIZE
    options = PageOptions()
    printed = False
    for number, page in enumerate(pages, 1):
        options = options_for(page)
        if number == 1:  # the same for all pages of a job
            yield options.tuning.begin()
        feed = escpos.feed(paper.mm(options.feed_mm))
        image = trim(fit_width(page.image, options.dots), options.trim)
        if image is not None:
            if printed and options.cut != ppd.CUT_PAGE and options.trim != ppd.TRIM_NONE:
                yield escpos.feed(paper.mm(PAGE_GAP_MM))
            yield escpos.raster(dither(image, options.dither))
            printed = True
            if options.cut == ppd.CUT_PAGE:
                yield feed + escpos.cut()
        log(f"PAGE: {number} 1")
    if printed and options.cut != ppd.CUT_PAGE:
        yield feed
        if options.cut == ppd.CUT_JOB:
            yield escpos.cut()
    yield options.tuning.end()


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
