"""Rendering documents into the exact dots that will be printed.

Every block becomes a black-and-white strip as wide as the paper; the strips
are stacked into one tall image. Text goes through Pango, the same text
engine GTK uses, so any installed font and any script (Arabic, Chinese,
emoji, ...) renders correctly.

In preview mode, hints such as "choose an image" are drawn in light gray.
Gray never reaches the printer: printing renders without the hints.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import os
import threading
from collections import OrderedDict

import cairo
import gi

gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Pango, PangoCairo  # noqa: E402
from PIL import Image, ImageDraw, ImageEnhance, ImageOps, UnidentifiedImageError  # noqa: E402

from . import barcode  # noqa: E402
from .dither import binarize, dither  # noqa: E402
from .document import (  # noqa: E402
    BarcodeBlock,
    Block,
    DividerBlock,
    Document,
    ImageBlock,
    ItemsBlock,
    QRBlock,
    SpacerBlock,
    TextBlock,
)
from .paper import Paper, get_paper  # noqa: E402

HINT = 200  # gray used for preview-only hints
TEXT_PADDING = 6  # dots kept clear at the left and right of text
TEXT_THRESHOLD = 150  # a little above 50 % so small text stays solid

MAX_BLOCK_HEIGHT = 30_000  # dots, almost 4 metres; Cairo stops at 32767

_ALIGN = {
    "left": Pango.Alignment.LEFT,
    "center": Pango.Alignment.CENTER,
    "right": Pango.Alignment.RIGHT,
}


class RenderError(Exception):
    """Something in the document can't be printed; the message says what."""


# ---------------------------------------------------------------- helpers


def _surface_to_gray(surface: cairo.ImageSurface) -> Image.Image:
    surface.flush()
    width, height = surface.get_width(), surface.get_height()
    rgb = Image.frombuffer(
        "RGB", (width, height), bytes(surface.get_data()), "raw", "BGRX", surface.get_stride(), 1
    )
    return rgb.convert("L")


def _place(strip: Image.Image, width: int, align: str, height: int | None = None) -> Image.Image:
    """Put ``strip`` on a white line of the full paper width."""
    height = strip.height if height is None else height
    canvas = Image.new("L", (width, height), 255)
    if align == "left":
        x = 0
    elif align == "right":
        x = width - strip.width
    else:
        x = (width - strip.width) // 2
    canvas.paste(strip, (x, (height - strip.height) // 2))
    return canvas


def render_text(
    text: str,
    width: int,
    *,
    font: str = "Sans",
    size: int = 28,
    bold: bool = False,
    italic: bool = False,
    underline: bool = False,
    invert: bool = False,
    align: str = "left",
    line_spacing: float = 1.0,
    padding: int = TEXT_PADDING,
    threshold: int = TEXT_THRESHOLD,
) -> Image.Image:
    """Lay out and draw text; returns a black-and-white strip."""
    measure = cairo.ImageSurface(cairo.FORMAT_RGB24, 1, 1)
    layout = PangoCairo.create_layout(cairo.Context(measure))

    options = cairo.FontOptions()
    options.set_antialias(cairo.ANTIALIAS_GRAY)
    options.set_hint_style(cairo.HINT_STYLE_SLIGHT)
    try:
        PangoCairo.context_set_font_options(layout.get_context(), options)
        layout.context_changed()
    except TypeError:
        pass  # older PyGObject without cairo.FontOptions support

    desc = Pango.FontDescription.from_string(font or "Sans")
    desc.set_absolute_size(max(4, int(size)) * Pango.SCALE)
    if bold:
        desc.set_weight(Pango.Weight.BOLD)
    if italic:
        desc.set_style(Pango.Style.ITALIC)
    layout.set_font_description(desc)
    layout.set_width(max(1, width - 2 * padding) * Pango.SCALE)
    layout.set_wrap(Pango.WrapMode.WORD_CHAR)
    layout.set_alignment(_ALIGN.get(align, Pango.Alignment.LEFT))
    if line_spacing and abs(line_spacing - 1.0) > 0.01:
        layout.set_line_spacing(float(line_spacing))
    if underline:
        attrs = Pango.AttrList()
        attrs.insert(Pango.attr_underline_new(Pango.Underline.SINGLE))
        layout.set_attributes(attrs)
    layout.set_text(text, -1)

    _ink, logical = layout.get_pixel_extents()
    pad_y = max(4, int(size) // 5) if invert else 0
    height = max(1, logical.height + 2 * pad_y)
    if height > MAX_BLOCK_HEIGHT:
        raise RenderError("This text is too long for one block. Split it up.")

    surface = cairo.ImageSurface(cairo.FORMAT_RGB24, width, height)
    ctx = cairo.Context(surface)
    background, ink = (0.0, 1.0) if invert else (1.0, 0.0)
    ctx.set_source_rgb(background, background, background)
    ctx.paint()
    ctx.set_source_rgb(ink, ink, ink)
    ctx.move_to(padding, pad_y - logical.y)
    PangoCairo.update_layout(ctx, layout)
    PangoCairo.show_layout(ctx, layout)

    gray = _surface_to_gray(surface)
    # For white-on-black text, the threshold works on the inverted image.
    if invert:
        return ImageOps.invert(binarize(ImageOps.invert(gray), threshold))
    return binarize(gray, threshold)


def text_width(text: str, *, font: str, size: int, bold: bool) -> int:
    """Width of the longest line, in dots, without wrapping."""
    surface = cairo.ImageSurface(cairo.FORMAT_RGB24, 1, 1)
    layout = PangoCairo.create_layout(cairo.Context(surface))
    desc = Pango.FontDescription.from_string(font or "Sans")
    desc.set_absolute_size(max(4, int(size)) * Pango.SCALE)
    if bold:
        desc.set_weight(Pango.Weight.BOLD)
    layout.set_font_description(desc)
    layout.set_text(text, -1)
    return layout.get_pixel_extents()[1].width


def _hint_text(text: str, width: int, size: int = 20) -> Image.Image:
    strip = render_text(text, width, size=size, align="center")
    return strip.point([HINT] * 128 + [255] * 128)


def _hint_box(width: int, height: int, text: str) -> Image.Image:
    box = Image.new("L", (width, height), 255)
    draw = ImageDraw.Draw(box)
    for x in range(4, width - 4, 12):
        draw.line([(x, 4), (min(x + 6, width - 5), 4)], fill=HINT, width=2)
        draw.line([(x, height - 5), (min(x + 6, width - 5), height - 5)], fill=HINT, width=2)
    for y in range(4, height - 4, 12):
        draw.line([(4, y), (4, min(y + 6, height - 5))], fill=HINT, width=2)
        draw.line([(width - 5, y), (width - 5, min(y + 6, height - 5))], fill=HINT, width=2)
    label = _hint_text(text, width - 24)
    box.paste(label, (12, (height - label.height) // 2))
    return box


# ---------------------------------------------------------------- blocks


def _render_text_block(block: TextBlock, paper: Paper, preview: bool) -> Image.Image | None:
    if not block.text.strip():
        return _hint_text("Empty text block", paper.width_dots) if preview else None
    return render_text(
        block.text,
        paper.width_dots,
        font=block.font,
        size=block.size,
        bold=block.bold,
        italic=block.italic,
        underline=block.underline,
        invert=block.invert,
        align=block.align,
        line_spacing=block.line_spacing,
    )


def _render_items_block(block: ItemsBlock, paper: Paper, preview: bool) -> Image.Image | None:
    if not block.rows:
        return _hint_text("No items yet", paper.width_dots) if preview else None
    style = {"font": block.font, "size": block.size, "bold": block.bold}
    gap = max(8, block.size // 2)
    inner = paper.width_dots - 2 * TEXT_PADDING
    count = max(len(row) for row in block.rows)

    # Right-hand columns are as wide as their widest cell, but always leave
    # at least a third of the line for the first column.
    widths = [
        max((text_width(row[i], **style) + 2 for row in block.rows if i < len(row)), default=0)
        for i in range(1, count)
    ]
    room = inner - inner // 3 - gap * len(widths)
    if sum(widths) > room:
        widths = [max(1, w * room // sum(widths)) for w in widths]
    first = inner - sum(widths) - gap * len(widths)

    lines = []
    for row in block.rows:
        cells = []
        x = TEXT_PADDING
        # A row with one cell (a heading or note) may use the whole line.
        for i, cell in enumerate(row):
            width = (inner if len(row) == 1 else first) if i == 0 else widths[i - 1]
            if cell.strip():
                strip = render_text(cell, width, padding=0, align="right" if i else "left", **style)
                cells.append((x, strip))
            x += width + gap
        height = max((s.height for _x, s in cells), default=block.size)
        line = Image.new("L", (paper.width_dots, height), 255)
        for left, strip in cells:
            line.paste(strip, (left, 0))
        lines.append(line)
    return stack(lines, paper.width_dots)


# Formats accepted for pictures that arrive as data, e.g. from a website.
DATA_FORMATS = ("PNG", "JPEG", "GIF", "WEBP", "BMP")
MAX_DATA_PIXELS = 40_000_000


def decode_picture(data: str) -> Image.Image:
    """Open a base64 picture, with or without a "data:image/...," prefix."""
    if data.startswith("data:"):
        data = data.partition(",")[2]
    try:
        raw = base64.b64decode("".join(data.split()), validate=True)
        with Image.open(io.BytesIO(raw), formats=DATA_FORMATS) as src:
            if src.width * src.height > MAX_DATA_PIXELS:
                raise RenderError("The picture is too large (40 megapixels at most).")
            return _flatten(src)
    except (binascii.Error, ValueError, UnidentifiedImageError, OSError,
            Image.DecompressionBombError):
        raise RenderError("The picture data isn't a valid PNG, JPEG, GIF, WebP or BMP.") from None


def load_picture(path: str) -> Image.Image:
    """Open any image Pillow understands as grayscale on a white background."""
    try:
        with Image.open(path) as src:
            return _flatten(src)
    except FileNotFoundError:
        raise RenderError(f"Image not found: {path}") from None
    except (UnidentifiedImageError, OSError) as exc:
        raise RenderError(f"Can't open image {os.path.basename(path)}: {exc}") from None


def _flatten(src: Image.Image) -> Image.Image:
    """Upright and grayscale, with transparency on white."""
    img = ImageOps.exif_transpose(src)
    if img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info):
        img = img.convert("RGBA")
        white = Image.new("RGBA", img.size, (255, 255, 255, 255))
        img = Image.alpha_composite(white, img)
    return img.convert("L")


def _render_image_block(block: ImageBlock, paper: Paper, preview: bool) -> Image.Image | None:
    width = paper.width_dots
    if not block.path and not block.data:
        return _hint_box(width, 140, "Drop an image here or choose one") if preview else None
    try:
        img = decode_picture(block.data) if block.data else load_picture(block.path)
    except RenderError as exc:
        if preview:
            return _hint_box(width, 140, str(exc))
        raise
    target = max(8, round(width * min(max(block.width, 5), 100) / 100))
    height = max(1, round(img.height * target / img.width))
    if height > MAX_BLOCK_HEIGHT:
        raise RenderError("This picture is too tall for its width.")
    img = img.resize((target, height), Image.Resampling.LANCZOS)
    if block.auto_contrast:
        img = ImageOps.autocontrast(img, cutoff=1)
    if block.brightness:
        img = ImageEnhance.Brightness(img).enhance(1 + block.brightness / 100)
    if block.contrast:
        img = ImageEnhance.Contrast(img).enhance(1 + block.contrast / 100)
    if block.invert:
        img = ImageOps.invert(img)
    return _place(dither(img, block.dither), width, block.align)


_QR_LEVELS = {"L": 1, "M": 0, "Q": 3, "H": 2}  # qrcode.constants values


def _render_qr_block(block: QRBlock, paper: Paper, preview: bool) -> Image.Image | None:
    width = paper.width_dots
    payload = block.payload()
    if not payload:
        return _hint_box(width, 140, "Type something to encode") if preview else None
    try:
        import qrcode
    except ImportError:
        message = "QR codes need the Python package “qrcode” (python3-qrcode)"
        if preview:
            return _hint_box(width, 140, message)
        raise RenderError(message) from None

    qr = qrcode.QRCode(
        error_correction=_QR_LEVELS.get(block.error_correction, 0), box_size=1, border=0
    )
    qr.add_data(payload)
    try:
        qr.make(fit=True)
    except Exception as exc:  # data too long for any QR version
        if preview:
            return _hint_box(width, 140, "Too much text for a QR code")
        raise RenderError(f"Too much text for a QR code: {exc}") from None
    matrix = qr.get_matrix()
    modules = len(matrix)
    quiet = 2  # blank modules around the code so phones can find it
    target = width * min(max(block.size, 10), 100) / 100
    module = max(1, int(target // modules))
    while module > 1 and (modules + 2 * quiet) * module > width:
        module -= 1
    code = Image.new("L", (modules, modules), 255)
    code.putdata([0 if cell else 255 for row in matrix for cell in row])
    code = code.resize((modules * module, modules * module), Image.Resampling.NEAREST)
    return _place(code, width, block.align, height=code.height + 2 * quiet * module)


# Narrower bars than this (a quarter of a millimetre) blur on thermal paper.
MIN_BAR_DOTS = 2
# The paper is wider than the print head, so this much blank space beside the
# printed area always counts towards the space a scanner needs.
PAPER_MARGIN_DOTS = 24


def _render_barcode_block(block: BarcodeBlock, paper: Paper, preview: bool) -> Image.Image | None:
    width = paper.width_dots
    if not block.data.strip():
        return _hint_box(width, 140, "Type something to encode") if preview else None
    try:
        code = barcode.encode(block.format, block.data)
        return _draw_barcode(code, block, paper)
    except (barcode.BarcodeError, RenderError) as exc:
        if preview:
            return _hint_box(width, 140, str(exc))
        raise RenderError(f"Barcode “{block.data.strip()[:40]}”: {exc}") from None


def _draw_barcode(code: barcode.Barcode, block: BarcodeBlock, paper: Paper) -> Image.Image:
    width = paper.width_dots
    count = len(code.modules)
    groups = code.groups if block.show_text else ()

    def margins(module: int) -> tuple[int, int]:
        """Dots to keep free left and right of the bars."""
        quiet = max(0, code.quiet * module - PAPER_MARGIN_DOTS)
        before = max((-start for _t, start, _e in groups), default=0) * module
        after = max((end - count for _t, _s, end in groups), default=0) * module
        return max(quiet, before), max(quiet, after)

    def fits(module: int) -> bool:
        return count * module + sum(margins(module)) <= width

    module = MIN_BAR_DOTS
    if not fits(module):
        raise RenderError(f"This is too long for a barcode on {paper.id[:-2]} mm paper. "
                          "Shorten it, or use a QR code.")
    target = width * min(max(block.size, 10), 100) / 100
    while count * (module + 1) <= target and fits(module + 1):
        module += 1

    bars_width = count * module
    left, right = margins(module)
    x0 = {"left": left, "right": width - right - bars_width}.get(
        block.align, min(max((width - bars_width) // 2, left), width - right - bars_width))
    bars = max(8, paper.mm(min(max(block.height_mm, 3), 100)))

    # The digits under the bars, as (strip, centre).
    labels = []
    if groups:
        size = min(10 * module, 32)
        labels = [(_label(text, size), x0 + (start + end) * module / 2)
                  for text, start, end in groups]
    elif block.show_text:
        # Control characters and doubled spaces have no useful printed form.
        text = " ".join("".join(c if c.isprintable() else " " for c in code.text).split())
        size = 24
        while size > 14 and text_width(text, font="Sans", size=size, bold=False) > width:
            size -= 2
        if text:
            labels = [(_label(text, size), x0 + bars_width / 2)]

    gap = 4
    label_height = max((strip.height for strip, _x in labels), default=0)
    pad = 8  # above and below, so the bars never touch the next block
    height = pad + bars + (gap + label_height if labels else 0) + pad
    img = Image.new("L", (width, height), 255)
    draw = ImageDraw.Draw(img)
    for i, bit in enumerate(code.modules):
        if bit == "1":
            guard = groups and any(start <= i < end for start, end in code.guards)
            bottom = pad + bars + (gap + label_height // 2 if guard else 0)
            draw.rectangle([x0 + i * module, pad, x0 + (i + 1) * module - 1, bottom - 1], fill=0)
    for strip, centre in labels:
        x = min(max(round(centre - strip.width / 2), 0), max(0, width - strip.width))
        img.paste(strip, (x, pad + bars + gap))
    return img


def _label(text: str, size: int) -> Image.Image:
    """One line of text, cut to its ink."""
    strip = render_text(text, text_width(text, font="Sans", size=size, bold=False) + 4,
                        size=size, padding=0)
    return strip.crop(ImageOps.invert(strip).getbbox() or (0, 0, 1, 1))


def _render_divider(block: DividerBlock, paper: Paper, preview: bool) -> Image.Image:
    width = paper.width_dots
    t = min(max(int(block.thickness), 1), 24)
    spacing = min(max(int(block.spacing), 0), 200)
    style = block.style

    if style == "cut":
        scissors = render_text("✂", width, size=max(30, t * 12), padding=0)
        bbox = ImageOps.invert(scissors).getbbox() or (0, 0, 1, scissors.height)
        scissors = scissors.crop((bbox[0], bbox[1], bbox[2], bbox[3]))
        line_h = max(scissors.height, t)
    elif style == "double":
        line_h = t * 3
    elif style == "zigzag":
        line_h = max(4, t * 3) + t
    else:
        line_h = t

    img = Image.new("L", (width, line_h + 2 * spacing), 255)
    draw = ImageDraw.Draw(img)
    top = spacing

    def dashes(y: int, x0: int, dash: int, gap: int) -> None:
        x = x0
        while x < width:
            draw.rectangle([x, y, min(x + dash, width) - 1, y + t - 1], fill=0)
            x += dash + gap

    if style == "solid":
        draw.rectangle([0, top, width - 1, top + t - 1], fill=0)
    elif style == "dashed":
        dashes(top, 0, max(8, t * 4), max(6, t * 3))
    elif style == "dotted":
        step = t * 3 if t > 1 else 4
        for x in range(t // 2, width - t + 1, step):
            if t >= 4:
                draw.ellipse([x, top, x + t - 1, top + t - 1], fill=0)
            else:
                draw.rectangle([x, top, x + t - 1, top + t - 1], fill=0)
    elif style == "double":
        draw.rectangle([0, top, width - 1, top + t - 1], fill=0)
        draw.rectangle([0, top + 2 * t, width - 1, top + 3 * t - 1], fill=0)
    elif style == "zigzag":
        amp = max(4, t * 3)
        points = []
        x = 0
        up = True
        while x <= width + amp:
            points.append((x, top + (0 if up else amp)))
            x += amp
            up = not up
        draw.line(points, fill=0, width=t, joint="curve")
    elif style == "cut":
        img.paste(scissors, (0, top))
        y = top + (line_h - t) // 2
        dash = max(8, t * 4)
        start = scissors.width + dash // 2
        x = start
        while x < width:
            draw.rectangle([x, y, min(x + dash, width) - 1, y + t - 1], fill=0)
            x += dash + max(6, t * 3)
    return img


def _render_spacer(block: SpacerBlock, paper: Paper, preview: bool) -> Image.Image:
    height = max(1, paper.mm(block.height_mm))
    img = Image.new("L", (paper.width_dots, height), 255)
    if preview and height >= 6:
        draw = ImageDraw.Draw(img)
        mid = paper.width_dots // 2
        for y in range(0, height, 6):
            draw.line([(mid, y), (mid, min(y + 2, height - 1))], fill=HINT)
    return img


_RENDERERS = {
    TextBlock: _render_text_block,
    ItemsBlock: _render_items_block,
    ImageBlock: _render_image_block,
    QRBlock: _render_qr_block,
    BarcodeBlock: _render_barcode_block,
    DividerBlock: _render_divider,
    SpacerBlock: _render_spacer,
}


# ---------------------------------------------------------------- documents


class Renderer:
    """Renders documents and remembers recent blocks, so editing one block
    in a long document only re-renders that block. Safe to share between
    threads."""

    def __init__(self, cache_size: int = 96):
        self._cache: OrderedDict[str, Image.Image | None] = OrderedDict()
        self._cache_size = cache_size
        self._lock = threading.Lock()

    def _key(self, block: Block, paper: Paper, preview: bool) -> str:
        # Hashed, because an embedded picture can be megabytes long.
        content = hashlib.sha256(block.cache_key().encode()).hexdigest()
        key = f"{paper.width_dots}|{preview}|{block.TYPE}|{content}"
        if isinstance(block, ImageBlock) and block.path and not block.data:
            try:
                st = os.stat(block.path)
                key += f"|{st.st_mtime_ns}|{st.st_size}"
            except OSError:
                key += "|missing"
        return key

    def render_block(self, block: Block, paper: Paper, preview: bool = False) -> Image.Image | None:
        key = self._key(block, paper, preview)
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
        strip = _RENDERERS[type(block)](block, paper, preview)
        with self._lock:
            self._cache[key] = strip
            while len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)
        return strip

    def render_strips(
        self, doc: Document, preview: bool = False
    ) -> list[tuple[Block, Image.Image | None]]:
        paper = get_paper(doc.paper)
        return [(b, self.render_block(b, paper, preview)) for b in doc.blocks]

    def render(self, doc: Document, preview: bool = False) -> Image.Image:
        """The whole document as one grayscale image, paper-wide."""
        paper = get_paper(doc.paper)
        strips = [s for _b, s in self.render_strips(doc, preview) if s is not None]
        if not strips:
            if preview:
                return _hint_box(paper.width_dots, 160, "Add a block to start")
            raise RenderError("There is nothing to print yet.")
        return stack(strips, paper.width_dots)


def stack(strips: list[Image.Image], width: int) -> Image.Image:
    height = sum(s.height for s in strips)
    page = Image.new("L", (width, max(1, height)), 255)
    y = 0
    for strip in strips:
        page.paste(strip, (0, y))
        y += strip.height
    return page


_default_renderer = Renderer()


def render_document(doc: Document, preview: bool = False) -> Image.Image:
    return _default_renderer.render(doc, preview)
