"""The document model: a print is a vertical stack of blocks.

Blocks are plain dataclasses, so documents save as readable JSON
(``.inkless`` files) and are easy to build from code or other programs.
"""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import asdict, dataclass, field, fields
from typing import Any, ClassVar

from .paper import DEFAULT_PAPER

FORMAT_NAME = "inkless"
FORMAT_VERSION = 1
FILE_EXTENSION = ".inkless"

ALIGNMENTS = ("left", "center", "right")


def _new_uid() -> str:
    return uuid.uuid4().hex[:10]


@dataclass
class Block:
    TYPE: ClassVar[str] = ""
    LABEL: ClassVar[str] = ""
    ICON: ClassVar[str] = ""

    # Identifies the block in the editor; never saved.
    uid: str = field(default_factory=_new_uid, compare=False, repr=False)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("uid", None)
        return {"type": self.TYPE, **data}

    def cache_key(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True)

    def summary(self) -> str:
        return self.LABEL

    def copy(self) -> Block:
        return block_from_dict(self.to_dict())


@dataclass
class TextBlock(Block):
    TYPE: ClassVar[str] = "text"
    LABEL: ClassVar[str] = "Text"
    ICON: ClassVar[str] = "insert-text-symbolic"

    text: str = ""
    font: str = "Sans"
    size: int = 28
    bold: bool = False
    italic: bool = False
    underline: bool = False
    invert: bool = False
    align: str = "left"
    line_spacing: float = 1.0

    def summary(self) -> str:
        for line in self.text.splitlines():
            if line.strip():
                return line.strip()
        return "Empty text"


MAX_COLUMNS = 4


def clean_rows(value: Any) -> list[list[str]]:
    """Check table rows from a file or the web API: lists of short lists."""
    if not isinstance(value, (list, tuple)):
        raise ValueError("rows must be a list of rows")
    rows = []
    for row in value:
        if not isinstance(row, (list, tuple)) or not 1 <= len(row) <= MAX_COLUMNS:
            raise ValueError(f"each row must be a list of 1 to {MAX_COLUMNS} cells")
        if not all(isinstance(cell, (str, int, float)) for cell in row):
            raise ValueError("cells must be text or numbers")
        rows.append([str(cell) for cell in row])
    return rows


@dataclass
class ItemsBlock(Block):
    """Rows such as "Coffee ... 2.50": the first column is left-aligned and
    wraps, the others line up on the right."""

    TYPE: ClassVar[str] = "items"
    LABEL: ClassVar[str] = "Items"
    ICON: ClassVar[str] = "inkless-items-symbolic"

    rows: list[list[str]] = field(default_factory=list)
    font: str = "Sans"
    size: int = 24
    bold: bool = False

    def summary(self) -> str:
        if not self.rows:
            return "No items"
        first = "  ".join(self.rows[0])
        return first if len(self.rows) == 1 else f"{first}  (+{len(self.rows) - 1})"

    def to_text(self) -> str:
        return "\n".join(" | ".join(row) for row in self.rows)

    @staticmethod
    def rows_from_text(text: str) -> list[list[str]]:
        """One row per line, with "|" between columns."""
        return [
            [cell.strip() for cell in line.split("|", MAX_COLUMNS - 1)]
            for line in text.splitlines()
            if line.strip()
        ]


@dataclass
class ImageBlock(Block):
    TYPE: ClassVar[str] = "image"
    LABEL: ClassVar[str] = "Image"
    ICON: ClassVar[str] = "insert-image-symbolic"

    path: str = ""
    data: str = ""  # base64 picture; used instead of path when set
    width: int = 100  # percent of the printable width
    align: str = "center"
    dither: str = "atkinson"
    brightness: int = 0  # -100 .. 100
    contrast: int = 0  # -100 .. 100
    auto_contrast: bool = True
    invert: bool = False

    def summary(self) -> str:
        if self.data:
            return "Embedded picture"
        return os.path.basename(self.path) if self.path else "No image chosen"


QR_ERROR_LEVELS = {
    "L": "Low (7 %)",
    "M": "Medium (15 %)",
    "Q": "Quartile (25 %)",
    "H": "High (30 %)",
}
WIFI_SECURITY = {"WPA": "WPA / WPA2 / WPA3", "WEP": "WEP", "nopass": "None (open)"}


def _wifi_escape(value: str) -> str:
    for char in ("\\", ";", ",", '"', ":"):
        value = value.replace(char, "\\" + char)
    return value


@dataclass
class QRBlock(Block):
    TYPE: ClassVar[str] = "qr"
    LABEL: ClassVar[str] = "QR code"
    ICON: ClassVar[str] = "inkless-qr-symbolic"

    kind: str = "text"  # "text" or "wifi"
    data: str = ""
    wifi_ssid: str = ""
    wifi_password: str = ""
    wifi_security: str = "WPA"
    wifi_hidden: bool = False
    size: int = 60  # percent of the printable width
    align: str = "center"
    error_correction: str = "M"

    def payload(self) -> str:
        if self.kind != "wifi":
            return self.data
        if not self.wifi_ssid:
            return ""
        security = self.wifi_security if self.wifi_security in WIFI_SECURITY else "WPA"
        parts = [f"T:{security}", f"S:{_wifi_escape(self.wifi_ssid)}"]
        if security != "nopass":
            parts.append(f"P:{_wifi_escape(self.wifi_password)}")
        if self.wifi_hidden:
            parts.append("H:true")
        return "WIFI:" + ";".join(parts) + ";;"

    def summary(self) -> str:
        if self.kind == "wifi":
            return f"Wi-Fi: {self.wifi_ssid}" if self.wifi_ssid else "Wi-Fi network"
        return self.data.strip().splitlines()[0] if self.data.strip() else "Empty QR code"


@dataclass
class BarcodeBlock(Block):
    TYPE: ClassVar[str] = "barcode"
    LABEL: ClassVar[str] = "Barcode"
    ICON: ClassVar[str] = "inkless-barcode-symbolic"

    data: str = ""
    format: str = "code128"  # see barcode.FORMATS
    size: int = 80  # percent of the printable width, at most
    height_mm: float = 12.0  # of the bars
    show_text: bool = True
    align: str = "center"

    def summary(self) -> str:
        return self.data.strip() or "Empty barcode"


DIVIDER_STYLES = {
    "solid": "Solid",
    "dashed": "Dashed",
    "dotted": "Dotted",
    "double": "Double",
    "zigzag": "Zigzag",
    "cut": "Cut here ✂",
}


@dataclass
class DividerBlock(Block):
    TYPE: ClassVar[str] = "divider"
    LABEL: ClassVar[str] = "Divider"
    ICON: ClassVar[str] = "inkless-divider-symbolic"

    style: str = "dashed"
    thickness: int = 2
    spacing: int = 10  # blank dots above and below

    def summary(self) -> str:
        return DIVIDER_STYLES.get(self.style, self.style)


@dataclass
class SpacerBlock(Block):
    TYPE: ClassVar[str] = "space"
    LABEL: ClassVar[str] = "Space"
    ICON: ClassVar[str] = "inkless-space-symbolic"

    height_mm: float = 5.0

    def summary(self) -> str:
        return f"{self.height_mm:g} mm"


BLOCK_TYPES: dict[str, type[Block]] = {
    cls.TYPE: cls
    for cls in (TextBlock, ItemsBlock, ImageBlock, QRBlock, BarcodeBlock, DividerBlock,
                SpacerBlock)
}


def block_from_dict(data: dict[str, Any]) -> Block:
    cls = BLOCK_TYPES.get(data.get("type", ""))
    if cls is None:
        raise ValueError(f"Unknown block type: {data.get('type')!r}")
    allowed = {f.name: f for f in fields(cls) if f.name != "uid"}
    kwargs = {}
    for name, value in data.items():
        f = allowed.get(name)
        if f is None:
            continue  # written by a newer version; ignore
        default = f.default
        if name == "rows":
            value = clean_rows(value)
        # Light type checking so a hand-edited file can't crash the app.
        if isinstance(default, bool):
            value = bool(value)
        elif isinstance(default, int) and not isinstance(value, bool):
            value = int(value)
        elif isinstance(default, float):
            value = float(value)
        elif isinstance(default, str):
            value = str(value)
        kwargs[name] = value
    return cls(**kwargs)


@dataclass
class Document:
    blocks: list[Block] = field(default_factory=list)
    paper: str = DEFAULT_PAPER

    def to_dict(self) -> dict[str, Any]:
        return {
            "format": FORMAT_NAME,
            "version": FORMAT_VERSION,
            "paper": self.paper,
            "blocks": [b.to_dict() for b in self.blocks],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], base_dir: str | None = None) -> Document:
        if data.get("format") != FORMAT_NAME:
            raise ValueError("Not an Inkless document")
        blocks = []
        for item in data.get("blocks", []):
            try:
                block = block_from_dict(item)
            except (ValueError, TypeError):
                continue
            if isinstance(block, ImageBlock) and block.path and base_dir:
                block.path = os.path.normpath(os.path.join(base_dir, block.path))
            blocks.append(block)
        return cls(blocks=blocks, paper=str(data.get("paper", DEFAULT_PAPER)))

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n"

    def save(self, path: str) -> None:
        tmp = f"{path}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(self.to_json())
        os.replace(tmp, path)

    @classmethod
    def load(cls, path: str) -> Document:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return cls.from_dict(data, base_dir=os.path.dirname(os.path.abspath(path)))

    def copy(self) -> Document:
        """A deep copy that keeps block ids (safe to hand to another thread)."""
        blocks = []
        for b in self.blocks:
            clone = b.copy()
            clone.uid = b.uid
            blocks.append(clone)
        return Document(blocks=blocks, paper=self.paper)
