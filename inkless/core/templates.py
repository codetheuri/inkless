"""Ready-made documents: templates to start from, and the test page."""

from __future__ import annotations

import datetime
import platform

from PIL import Image, ImageDraw

from .. import __version__
from .dither import MODES, dither
from .document import (
    BarcodeBlock,
    DividerBlock,
    Document,
    ImageBlock,
    ItemsBlock,
    QRBlock,
    SpacerBlock,
    TextBlock,
)
from .paper import Paper, get_paper
from .render import Renderer, render_text, stack
from .transport import PrinterInfo
from .tuning import COMMANDS, DARKNESS


def welcome(paper: str = "58mm") -> Document:
    return Document(
        paper=paper,
        blocks=[
            TextBlock(text="Hello, Inkless!", size=36, bold=True, align="center", invert=True),
            SpacerBlock(height_mm=2),
            TextBlock(
                text="Edit the blocks on the left.\nDrop a photo anywhere.\nPress Ctrl+P to print.",
                size=24,
                align="center",
            ),
            DividerBlock(style="zigzag"),
            QRBlock(data="Printed with Inkless", size=45),
            TextBlock(text="Scan me", size=20, align="center", italic=True),
        ],
    )


def receipt(paper: str = "58mm") -> Document:
    items = [["Coffee", "2.50"], ["Croissant", "3.20"], ["Orange juice", "4.00"]]
    return Document(
        paper=paper,
        blocks=[
            TextBlock(text="MY SHOP", size=44, bold=True, align="center"),
            TextBlock(text="12 Market Street\nOpen daily 8:00–18:00", size=20, align="center"),
            DividerBlock(style="dashed"),
            ItemsBlock(rows=items),
            DividerBlock(style="double"),
            ItemsBlock(rows=[["TOTAL", "9.70"]], size=32, bold=True),
            SpacerBlock(height_mm=3),
            QRBlock(data="https://example.com", size=40),
            TextBlock(text="Thank you! Come again.", size=22, align="center", italic=True),
        ],
    )


def wifi_card(paper: str = "58mm") -> Document:
    return Document(
        paper=paper,
        blocks=[
            TextBlock(text="Free Wi-Fi", size=40, bold=True, align="center"),
            TextBlock(text="Scan to join", size=22, align="center"),
            QRBlock(kind="wifi", wifi_ssid="MyNetwork", wifi_password="password", size=70),
            TextBlock(text="Network: MyNetwork\nPassword: password", size=22, align="center"),
            DividerBlock(style="cut"),
        ],
    )


def todo_note(paper: str = "58mm") -> Document:
    return Document(
        paper=paper,
        blocks=[
            TextBlock(text="TO DO", size=36, bold=True, align="center", invert=True),
            SpacerBlock(height_mm=2),
            TextBlock(
                text="☐ Buy paper rolls\n☐ Reply to emails\n☐ Ship today's orders",
                size=28,
                line_spacing=1.3,
            ),
            DividerBlock(style="zigzag"),
        ],
    )


def label(paper: str = "58mm") -> Document:
    return Document(
        paper=paper,
        blocks=[
            TextBlock(text="TO", size=20, bold=True),
            TextBlock(text="Jane Doe", size=40, bold=True),
            TextBlock(text="221 Example Road\nSpringfield 12345", size=26),
            DividerBlock(style="solid", thickness=3),
            TextBlock(text="FROM  My Shop, 12 Market Street", size=18),
        ],
    )


def price_tag(paper: str = "58mm") -> Document:
    return Document(
        paper=paper,
        blocks=[
            TextBlock(text="House Blend Coffee", size=30, bold=True, align="center"),
            TextBlock(text="Whole beans, 250 g", size=20, align="center"),
            TextBlock(text="7.50", size=90, bold=True, align="center"),
            # Numbers starting with 2 are reserved for a shop's own products.
            BarcodeBlock(data="2000000001043", format="ean13"),
            DividerBlock(style="cut"),
        ],
    )


def photo(paper: str = "58mm") -> Document:
    return Document(
        paper=paper,
        blocks=[
            ImageBlock(),
            TextBlock(text="A moment worth keeping", size=22, align="center", italic=True),
        ],
    )


TEMPLATES = {
    "receipt": ("Receipt", receipt),
    "wifi": ("Wi-Fi card", wifi_card),
    "todo": ("To-do note", todo_note),
    "label": ("Address label", label),
    "price": ("Price tag", price_tag),
    "photo": ("Photo print", photo),
    "blank": ("Blank", lambda paper="58mm": Document(paper=paper)),
}


# ------------------------------------------------------------ test page


def _ruler(paper: Paper) -> Image.Image:
    """Millimetre ruler across the whole line, with solid bars at both
    edges: if you can see both bars, the full width prints."""
    width = paper.width_dots
    img = Image.new("L", (width, 64), 255)
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, 2, 63], fill=0)
    draw.rectangle([width - 3, 0, width - 1, 63], fill=0)
    mm = 0
    while True:
        x = paper.mm(mm)
        if x >= width - 3:
            break
        length = 26 if mm % 10 == 0 else 16 if mm % 5 == 0 else 8
        draw.line([(x, 0), (x, length)], fill=0, width=2 if mm % 10 == 0 else 1)
        if mm % 10 == 0 and mm:
            number = render_text(str(mm), 40, size=16, padding=0, align="center")
            img.paste(number, (x - 20, 30), mask=number.point(lambda v: 255 - v))
        mm += 1
    return img


def _gradients(paper: Paper) -> list[Image.Image]:
    width = paper.width_dots
    ramp = Image.linear_gradient("L").rotate(90, expand=True).resize((width, 36))
    ramp = ramp.transpose(Image.Transpose.FLIP_LEFT_RIGHT)  # light on the left
    strips = []
    for mode, (name, _desc) in MODES.items():
        strips.append(render_text(name, width, size=18))
        strips.append(dither(ramp, mode))
        strips.append(Image.new("L", (width, 6), 255))
    return strips


def test_page(paper_id: str = "58mm", printer: PrinterInfo | None = None) -> Image.Image:
    paper = get_paper(paper_id)
    width = paper.width_dots
    renderer = Renderer()

    def blocks(*items) -> list[Image.Image]:
        return [s for b in items if (s := renderer.render_block(b, paper)) is not None]

    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    info = [f"Inkless {__version__} · {platform.system()}", now]
    if printer:
        info.insert(0, f"{printer.name} · {printer.connection}")
    info.append(f"Paper: {paper.label}, {width} dots = {paper.width_mm:.0f} mm")

    strips = blocks(
        TextBlock(text="INKLESS", size=56, bold=True, align="center", invert=True),
        TextBlock(text="Test page", size=26, align="center"),
        TextBlock(text="\n".join(info), size=18, align="center"),
        DividerBlock(style="dashed"),
        TextBlock(text="Both black edge bars should print:", size=18),
    )
    strips.append(_ruler(paper))
    strips += blocks(DividerBlock(style="dashed"), TextBlock(text="Dithering", size=22, bold=True))
    strips += _gradients(paper)
    strips += blocks(
        DividerBlock(style="dashed"),
        TextBlock(text="Text sizes", size=22, bold=True),
        TextBlock(text="Small 18 · the quick brown fox", size=18),
        TextBlock(text="Normal 24 · jumps over", size=24),
        TextBlock(text="Large 36", size=36, bold=True),
        TextBlock(text="Hello · Привет · Γειά · مرحبا · 你好", size=22, align="center"),
        DividerBlock(style="dotted"),
        QRBlock(data="Inkless test page: it works!", size=45),
        TextBlock(text="If this QR scans, you're all set.", size=18, align="center"),
        DividerBlock(style="cut"),
    )
    return stack(strips, width)


def darkness_strips(paper_id: str, commands: str,
                    cat: bool = False) -> list[tuple[str, Image.Image]]:
    """What the darkness test prints: for each level, a strip that shows
    whether text stays sharp, thin lines survive and black is really black."""
    paper = get_paper(paper_id)
    width = paper.width_dots
    strips = []
    for level, name in DARKNESS.items():
        title = render_text(name, width, size=30, bold=True)
        sample = render_text("The quick brown fox jumps over the lazy dog 0123456789",
                             width, size=18)
        pattern = Image.new("L", (width, 48), 255)
        draw = ImageDraw.Draw(pattern)
        for i, x in enumerate(range(0, width // 3 - 8, 8)):
            draw.rectangle([x, 0, x + i % 3, 39], fill=0)  # lines 1, 2 and 3 dots wide
        ramp = Image.linear_gradient("L").rotate(90, expand=True).resize((width // 3, 40))
        pattern.paste(dither(ramp, "atkinson"), (width // 3, 0))
        draw.rectangle([width * 2 // 3 + 8, 0, width - 1, 39], fill=0)
        strips.append((level, stack([title, sample, pattern], width)))
    intro = stack([
        render_text("Darkness test", width, size=36, bold=True, align="center"),
        render_text("Pick the strip with the blackest black where the text is still sharp." + (
                    "" if cat else " If all look the same, try the other printer commands.\n"
                    f"This test: {COMMANDS[commands]} commands"), width, size=18, align="center"),
        Image.new("L", (width, 16), 255),
    ], width)
    level, first = strips[0]
    strips[0] = level, stack([intro, first], width)
    return strips
