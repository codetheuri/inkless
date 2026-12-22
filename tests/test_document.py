import json

import pytest

from inkless.core.document import (
    BLOCK_TYPES,
    DividerBlock,
    Document,
    ImageBlock,
    ItemsBlock,
    QRBlock,
    SpacerBlock,
    TextBlock,
    block_from_dict,
)


def sample():
    return Document(
        paper="80mm",
        blocks=[
            TextBlock(text="Hi", size=30, bold=True),
            ImageBlock(path="/tmp/x.png", dither="floyd"),
            QRBlock(kind="wifi", wifi_ssid="Home", wifi_password="pw"),
            DividerBlock(style="zigzag"),
            SpacerBlock(height_mm=7.5),
        ],
    )


def test_round_trip(tmp_path):
    path = tmp_path / "doc.inkless"
    sample().save(str(path))
    loaded = Document.load(str(path))
    assert loaded == sample()  # uids are excluded from comparison
    assert json.loads(path.read_text())["format"] == "inkless"


def test_uids_are_not_saved():
    data = sample().to_dict()
    assert all("uid" not in block for block in data["blocks"])


def test_relative_image_paths_resolve_against_document(tmp_path):
    (tmp_path / "pics").mkdir()
    doc = {"format": "inkless", "blocks": [{"type": "image", "path": "pics/a.png"}]}
    loaded = Document.from_dict(doc, base_dir=str(tmp_path))
    assert loaded.blocks[0].path == str(tmp_path / "pics" / "a.png")


def test_unknown_blocks_and_fields_are_ignored():
    doc = Document.from_dict({
        "format": "inkless",
        "blocks": [
            {"type": "hologram"},
            {"type": "text", "text": "ok", "sparkles": True, "size": "40"},
        ],
    })
    assert len(doc.blocks) == 1
    assert doc.blocks[0].text == "ok" and doc.blocks[0].size == 40


def test_copy_keeps_uids_but_is_independent():
    doc = sample()
    clone = doc.copy()
    assert [b.uid for b in clone.blocks] == [b.uid for b in doc.blocks]
    clone.blocks[0].text = "changed"
    assert doc.blocks[0].text == "Hi"


def test_wifi_payload_escapes_special_characters():
    qr = QRBlock(kind="wifi", wifi_ssid='My;Net"', wifi_password="a:b,c\\")
    assert qr.payload() == 'WIFI:T:WPA;S:My\\;Net\\";P:a\\:b\\,c\\\\;;'


def test_wifi_open_network_and_hidden():
    qr = QRBlock(kind="wifi", wifi_ssid="Cafe", wifi_security="nopass", wifi_hidden=True)
    assert qr.payload() == "WIFI:T:nopass;S:Cafe;H:true;;"


def test_every_block_type_round_trips_with_defaults():
    for cls in BLOCK_TYPES.values():
        block = cls()
        assert block_from_dict(block.to_dict()) == block


def test_items_text_round_trip_and_validation():
    rows = ItemsBlock.rows_from_text("Coffee | 2 | 5.00\n\nNote\n")
    assert rows == [["Coffee", "2", "5.00"], ["Note"]]
    assert ItemsBlock.rows_from_text(ItemsBlock(rows=rows).to_text()) == rows
    assert block_from_dict({"type": "items", "rows": [["a", 2.5]]}).rows == [["a", "2.5"]]
    for bad in ("text", ["text"], [[]], [[{}]], [["a"] * 9]):
        with pytest.raises(ValueError):
            block_from_dict({"type": "items", "rows": bad})
