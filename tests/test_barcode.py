import random
import string

import pytest

from inkless.core import barcode, templates
from inkless.core.barcode import BarcodeError, encode
from inkless.core.document import BarcodeBlock, Document
from inkless.core.paper import PAPERS
from inkless.core.render import HINT, MIN_BAR_DOTS, Renderer, RenderError

SAMPLES = [
    ("code128", "ABC-123"), ("code128", "a"), ("code128", "00012345678905"),
    ("code128", "Ticket #42~"), ("code128", "A1234567B"), ("code128", "x123456"),
    ("ean13", "4006381333931"), ("ean13", "978-0-306-40615-7"), ("ean13", "200000000104"),
    ("ean8", "96385074"), ("ean8", "1234567"), ("upca", "036000291452"),
]


def render(paper="58mm", preview=False, **fields):
    return Renderer().render(Document([BarcodeBlock(**fields)], paper=paper), preview=preview)


def scan(img):
    """Read the picture the way it comes out on paper: with a white margin."""
    zxingcpp = pytest.importorskip("zxingcpp")
    from PIL import ImageOps

    return [(r.format, r.text) for r in zxingcpp.read_barcodes(ImageOps.expand(img, 40, 255))]


def test_tables_are_well_formed():
    symbols = barcode._CODE128
    assert len(symbols) == len(set(symbols)) == 107
    assert all(sum(map(int, s)) == 11 for s in symbols[:-1])
    assert all(sum(map(int, s[::2])) % 2 == 0 for s in symbols[:-1]), "bars add up to even"


@pytest.mark.parametrize("digits, check", [
    ("400638133393", "1"), ("978030640615", "7"), ("9638507", "4"), ("03600029145", "2"),
])
def test_check_digits(digits, check):
    assert barcode.check_digit(digits) == check


def test_code128_is_as_short_as_possible():
    assert barcode._code128_symbols("123456") == [105, 12, 34, 56]
    assert barcode._code128_symbols("ABC") == [104, 33, 34, 35]
    assert barcode._code128_symbols("AB123456")[-4:] == [99, 12, 34, 56]
    # Two digits in the middle of text aren't worth switching tables for.
    assert len(barcode._code128_symbols("ab12cd")) == 7


@pytest.mark.parametrize("kind, data, message", [
    ("ean13", "4006381333932", "should end in 1"),
    ("ean13", "12345", "13 digits"),
    ("ean13", "40063813339AB", "only have digits"),
    ("ean8", "١٢٣٤٥٦٧", "only have digits"),
    ("upca", "", "digits"),
    ("code128", "Café", "é"),
    ("code128", "x" * 500, "QR code"),
    ("nope", "1", "Unknown"),
])
def test_mistakes_are_explained(kind, data, message):
    with pytest.raises(BarcodeError) as info:
        encode(kind, data)
    assert message in str(info.value)


@pytest.mark.parametrize("paper", list(PAPERS))
@pytest.mark.parametrize("kind, data", SAMPLES)
def test_every_kind_scans(kind, data, paper):
    expected = encode(kind, data).text
    for fields in ({}, {"size": 20}, {"size": 100}, {"align": "left"}, {"align": "right"},
                   {"show_text": False}, {"height_mm": 5}):
        img = render(paper, data=data, format=kind, **fields)
        assert img.width == PAPERS[paper].width_dots
        texts = [text for _format, text in scan(img)]
        # UPC-A is an EAN-13 starting with 0, and readers may report it so.
        assert texts in ([expected], ["0" + expected]), fields


def test_random_code128_scans():
    rng = random.Random(128)
    for _ in range(150):
        alphabet = rng.choice([string.digits, string.ascii_letters + string.digits,
                               string.digits * 6 + string.ascii_uppercase + "-./ "])
        data = "".join(rng.choices(alphabet, k=rng.randint(1, 12))).strip() or "0"
        assert [text for _f, text in scan(render("80mm", data=data))] == [data]


def test_control_characters_scan():
    data = "AB\tCD\x1d12"
    assert [text for _f, text in scan(render(data=data))] in ([data], ["AB<HT>CD<GS>12"])


def test_too_long_is_refused_rather_than_printed_too_fine():
    with pytest.raises(RenderError, match="QR code"):
        render(data="this is much too long for it")
    render("58mm", data="1" * 20)  # digits take half the space


def test_bars_are_never_too_narrow():
    row = render(data="ABC-123", size=10, show_text=False).crop((0, 20, 384, 21)).tobytes()
    runs = [len(run) for run in row.replace(b"\xff", b" ").split()]
    assert min(runs) >= MIN_BAR_DOTS


def test_mistakes_show_in_the_preview_and_stop_the_print():
    assert HINT in set(render(preview=True, data="123", format="ean13").tobytes())
    with pytest.raises(RenderError, match="13 digits"):
        render(data="123", format="ean13")


def test_price_tag_scans():
    assert [t for _f, t in scan(Renderer().render(templates.price_tag()))] == ["2000000001043"]
