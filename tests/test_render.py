import base64
import io

import pytest
from PIL import Image, ImageOps

from inkless.core import templates
from inkless.core.document import (
    DIVIDER_STYLES,
    DividerBlock,
    Document,
    ImageBlock,
    ItemsBlock,
    QRBlock,
    SpacerBlock,
    TextBlock,
)
from inkless.core.render import HINT, Renderer, RenderError


def colors(img):
    return set(img.tobytes())


@pytest.fixture
def renderer():
    return Renderer()


def test_text_is_paper_wide_and_binary(renderer):
    img = renderer.render(Document([TextBlock(text="Hello")]))
    assert img.width == 384
    assert colors(img) == {0, 255}


def test_80mm_paper_is_wider(renderer):
    img = renderer.render(Document([TextBlock(text="Hello")], paper="80mm"))
    assert img.width == 576


def test_long_text_wraps_instead_of_overflowing(renderer):
    short = renderer.render(Document([TextBlock(text="word")]))
    long = renderer.render(Document([TextBlock(text="word " * 40)]))
    assert long.width == short.width
    assert long.height > short.height * 3


def test_inverted_text_has_black_band(renderer):
    img = renderer.render(Document([TextBlock(text="Hi", invert=True)]))
    black = sum(1 for v in img.tobytes() if v == 0)
    assert black > img.width * img.height * 0.6


@pytest.mark.parametrize("style", list(DIVIDER_STYLES))
def test_dividers(renderer, style):
    img = renderer.render(Document([DividerBlock(style=style)]))
    assert img.width == 384 and 0 in colors(img)


def test_spacer_height_in_mm(renderer):
    img = renderer.render(Document([SpacerBlock(height_mm=10)]))
    assert img.height == 80  # 8 dots per mm


def test_image_block_scales_and_dithers(renderer, tmp_path):
    path = tmp_path / "pic.png"
    Image.linear_gradient("L").resize((200, 100)).save(path)
    img = renderer.render(Document([ImageBlock(path=str(path), width=50)]))
    assert img.size == (384, 96)
    assert colors(img) == {0, 255}


def test_transparent_images_get_white_background(renderer, tmp_path):
    path = tmp_path / "clear.png"
    Image.new("RGBA", (40, 40), (0, 0, 0, 0)).save(path)
    img = renderer.render(Document([ImageBlock(path=str(path), auto_contrast=False)]))
    assert colors(img) == {255}


def test_qr_code_renders(renderer):
    pytest.importorskip("qrcode")
    img = renderer.render(Document([QRBlock(data="https://example.com", size=50)]))
    assert img.width == 384 and colors(img) == {0, 255}


def test_preview_hints_are_gray_and_never_printed(renderer):
    doc = Document([ImageBlock(), TextBlock(text="x")])
    preview = renderer.render(doc, preview=True)
    assert HINT in colors(preview)
    printed = renderer.render(doc)
    assert HINT not in colors(printed)


def test_missing_image_fails_clearly_when_printing(renderer):
    doc = Document([ImageBlock(path="/nonexistent/photo.jpg")])
    with pytest.raises(RenderError, match="not found"):
        renderer.render(doc)


def test_empty_document_cannot_print(renderer):
    with pytest.raises(RenderError):
        renderer.render(Document())


def test_cache_returns_same_strip(renderer):
    block = TextBlock(text="cached")
    paper_doc = Document([block])
    renderer.render(paper_doc)
    first = renderer.render_strips(paper_doc)[0][1]
    second = renderer.render_strips(paper_doc)[0][1]
    assert first is second


@pytest.mark.parametrize("key", list(templates.TEMPLATES))
def test_templates_render(renderer, key):
    _label, factory = templates.TEMPLATES[key]
    img = renderer.render(factory(), preview=True)
    assert img.width == 384


def test_test_page_renders():
    img = templates.test_page()
    assert img.width == 384 and img.height > 600


def test_items_line_up_on_the_right(renderer):
    img = renderer.render(Document([ItemsBlock(rows=[["Tea", "1.00"], ["Cake", "10.00"]])]))
    half = img.height // 2
    edges = [ImageOps.invert(img.crop((0, y, 384, y + half))).getbbox()[2] for y in (0, half)]
    assert abs(edges[0] - edges[1]) <= 2 and edges[0] > 360


def test_long_items_wrap_without_touching_prices(renderer):
    short = renderer.render(Document([ItemsBlock(rows=[["x", "1.00"]])]))
    long = renderer.render(Document([ItemsBlock(rows=[["word " * 20, "1.00"]])]))
    assert long.height > 2 * short.height
    wide = renderer.render(Document([ItemsBlock(rows=[["a", "b" * 200, "c" * 200, "d"]])]))
    assert wide.width == 384


def test_embedded_pictures(renderer):
    buf = io.BytesIO()
    Image.new("L", (10, 10), 0).save(buf, "PNG")
    data = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    img = renderer.render(Document([ImageBlock(data=data, auto_contrast=False)]))
    assert img.size == (384, 384) and colors(img) == {0}
    for bad in ("nonsense!", "data:image/png;base64,AAAA"):
        with pytest.raises(RenderError):
            renderer.render(Document([ImageBlock(data=bad)]))
