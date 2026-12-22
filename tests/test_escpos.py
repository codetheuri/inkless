from PIL import Image

from inkless.core import escpos


def test_raster_header_and_bits():
    img = Image.new("L", (16, 2), 255)
    img.putpixel((0, 0), 0)  # top-left dot black
    img.putpixel((15, 1), 0)  # bottom-right dot black
    data = escpos.raster(img)
    # GS v 0, mode 0, 2 bytes per row, 2 rows
    assert data[:8] == b"\x1dv0\x00\x02\x00\x02\x00"
    assert data[8:] == bytes([0b10000000, 0, 0, 0b00000001])


def test_raster_pads_width_to_multiple_of_8():
    img = Image.new("L", (10, 1), 0)  # all black
    data = escpos.raster(img)
    assert data[4] == 2  # 16 dots -> 2 bytes per row
    assert data[8:] == bytes([0xFF, 0b11000000])


def test_raster_splits_tall_images_into_bands():
    img = Image.new("L", (8, 300), 255)
    data = escpos.raster(img, band_height=128)
    assert data.count(b"\x1dv0") == 3
    rows = [data[i + 6] | data[i + 7] << 8 for i in range(len(data)) if data[i : i + 3] == b"\x1dv0"]
    assert rows == [128, 128, 44]


def test_feed_splits_large_values():
    assert escpos.feed(300) == b"\x1bJ\xff\x1bJ\x2d"
    assert escpos.feed(0) == b""


def test_encode_job_structure():
    img = Image.new("L", (8, 1), 255)
    job = escpos.encode_job(img, feed_dots=10, cut_paper=True)
    assert job.startswith(escpos.INITIALIZE)
    assert job.endswith(b"\x1bJ\x0a" + escpos.cut())


def test_parse_status_ready():
    status = escpos.parse_status(0x12, 0x12, 0x12)
    assert status is not None and status.ready and status.summary == "Ready"


def test_parse_status_problems():
    assert escpos.parse_status(0x1A).summary == "Offline"
    assert escpos.parse_status(0x12, 0x16).summary == "Cover open"
    assert escpos.parse_status(0x12, 0x12, 0x72).summary == "Out of paper"
    assert escpos.parse_status(0x12, 0x12, 0x1E).summary == "Paper running low"


def test_parse_status_rejects_garbage():
    assert escpos.parse_status(None) is None
    assert escpos.parse_status(0xFF) is None
    # Invalid secondary replies are ignored rather than trusted.
    assert escpos.parse_status(0x12, 0xFF, 0x00).ready
