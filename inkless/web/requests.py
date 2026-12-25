"""Turning untrusted JSON into something safe to print."""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any

from PIL import Image

from ..core.barcode import FORMATS
from ..core.dither import MODES
from ..core.document import (
    ALIGNMENTS,
    BLOCK_TYPES,
    DIVIDER_STYLES,
    QR_ERROR_LEVELS,
    WIFI_SECURITY,
    Document,
    block_from_dict,
)
from ..core.paper import PAPERS
from ..core.render import Renderer, RenderError

MAX_BLOCKS = 500
MAX_ROWS = 500
MAX_TEXT = 20_000
MAX_COPIES = 20
MAX_LENGTH_MM = 3000  # three metres of paper is surely a mistake

CHOICES = {
    "align": ALIGNMENTS,
    "dither": tuple(MODES),
    "style": tuple(DIVIDER_STYLES),
    "format": tuple(FORMATS),
    "kind": ("text", "wifi"),
    "error_correction": tuple(QR_ERROR_LEVELS),
    "wifi_security": tuple(WIFI_SECURITY),
}
RANGES = {
    ("text", "size"): (8, 240),
    ("items", "size"): (8, 240),
    ("qr", "size"): (10, 100),
    ("barcode", "size"): (10, 100),
    ("barcode", "height_mm"): (3, 100),
    ("image", "width"): (5, 100),
    ("image", "brightness"): (-100, 100),
    ("image", "contrast"): (-100, 100),
    ("text", "line_spacing"): (0.5, 4),
    ("divider", "thickness"): (1, 24),
    ("divider", "spacing"): (0, 200),
    ("space", "height_mm"): (0, 200),
}
REQUEST_FIELDS = ("blocks", "paper", "printer", "copies", "cut", "feed_mm", "wait")


class BadRequest(Exception):
    """The request can't be printed; the message tells the developer why."""


@dataclass(frozen=True)
class PrintRequest:
    document: Document
    printer: str | None
    copies: int
    cut: bool | None
    feed_mm: float | None
    wait: bool

    def render(self) -> Image.Image:
        try:
            # A fresh renderer, so strangers' content isn't kept in memory.
            return Renderer(cache_size=1).render(self.document)
        except RenderError as exc:
            raise BadRequest(str(exc)) from None


def _number(value: Any, name: str, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise BadRequest(f"{name} must be a number from {low:g} to {high:g}.")
    return value


def _block(item: Any, where: str):
    if not isinstance(item, dict):
        raise BadRequest(f"{where} must be an object like {{\"type\": \"text\", \"text\": \"Hi\"}}.")
    kind = item.get("type")
    cls = BLOCK_TYPES.get(kind) if isinstance(kind, str) else None
    if cls is None:
        raise BadRequest(f"{where}.type must be one of: {', '.join(BLOCK_TYPES)}.")
    if "path" in item:
        raise BadRequest(f"{where}: send the picture itself as base64 in \"data\", not a path.")
    known = {f.name: f for f in fields(cls)}
    known.pop("uid")
    known.pop("path", None)
    for name, value in item.items():
        if name == "type":
            continue
        if name not in known:
            raise BadRequest(f"{where} has no \"{name}\". A {kind} block takes: {', '.join(known)}.")
        label = f"{where}.{name}"
        default = known[name].default
        if name in CHOICES:
            if value not in CHOICES[name]:
                raise BadRequest(f"{label} must be one of: {', '.join(CHOICES[name])}.")
        elif (kind, name) in RANGES:
            _number(value, label, *RANGES[kind, name])
        elif isinstance(default, bool):
            if not isinstance(value, bool):
                raise BadRequest(f"{label} must be true or false.")
        elif isinstance(default, str):
            if not isinstance(value, str):
                raise BadRequest(f"{label} must be text.")
            if name != "data" or kind != "image":
                if len(value) > MAX_TEXT:
                    raise BadRequest(f"{label} is longer than {MAX_TEXT} characters.")
    if kind == "image" and not item.get("data"):
        raise BadRequest(f"{where}.data is missing: the picture as base64 or a data: URL.")
    try:
        block = block_from_dict(item)
    except (ValueError, TypeError, OverflowError) as exc:
        raise BadRequest(f"{where}: {exc}.") from None
    if kind == "items":
        if len(block.rows) > MAX_ROWS:
            raise BadRequest(f"{where} has more than {MAX_ROWS} rows.")
        if sum(len(cell) for row in block.rows for cell in row) > MAX_TEXT:
            raise BadRequest(f"{where} is longer than {MAX_TEXT} characters.")
    return block


def _length_limit(document: Document) -> None:
    """Refuse absurdly long prints before spending time drawing them."""
    dots = 0
    for block in document.blocks:
        if block.TYPE == "text":
            # At worst every character gets its own line.
            dots += block.size * block.line_spacing * (block.text.count("\n") + 1)
        elif block.TYPE == "items":
            dots += block.size * len(block.rows)
        elif block.TYPE == "space":
            dots += block.height_mm * 8
    if dots > MAX_LENGTH_MM * 8:
        raise BadRequest(f"This would be longer than {MAX_LENGTH_MM / 1000:g} metres of paper.")


def parse(body: Any, default_paper: str) -> PrintRequest:
    if not isinstance(body, dict):
        raise BadRequest("Send a JSON object with a \"blocks\" list.")
    unknown = [k for k in body if k not in REQUEST_FIELDS]
    if unknown:
        raise BadRequest(f"Unknown field \"{unknown[0]}\". Use: {', '.join(REQUEST_FIELDS)}.")
    items = body.get("blocks")
    if not isinstance(items, list) or not items:
        raise BadRequest("\"blocks\" must be a list with at least one block.")
    if len(items) > MAX_BLOCKS:
        raise BadRequest(f"At most {MAX_BLOCKS} blocks per print.")
    paper = body.get("paper", default_paper)
    if paper not in tuple(PAPERS):
        raise BadRequest(f"paper must be one of: {', '.join(PAPERS)}.")
    printer = body.get("printer")
    if printer is not None and not isinstance(printer, str):
        raise BadRequest("printer must be a printer's name.")
    copies = _number(body.get("copies", 1), "copies", 1, MAX_COPIES)
    if copies != int(copies):
        raise BadRequest("copies must be a whole number.")
    for name in ("cut", "wait"):
        if not isinstance(body.get(name, False), bool):
            raise BadRequest(f"{name} must be true or false.")
    feed = body.get("feed_mm")
    if feed is not None:
        feed = _number(feed, "feed_mm", 0, 100)
    document = Document([_block(b, f"blocks[{i}]") for i, b in enumerate(items)], paper=paper)
    _length_limit(document)
    return PrintRequest(document, printer, int(copies), body.get("cut"), feed,
                        body.get("wait", False))


def check_length(image: Image.Image) -> None:
    if image.height > MAX_LENGTH_MM * 8:
        raise BadRequest(f"This is longer than {MAX_LENGTH_MM / 1000:g} metres of paper.")
