"""IPP messages (RFC 8010): a small binary format of tagged attributes."""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, BinaryIO, NamedTuple

# Group tags
OPERATION, JOB, END, PRINTER, UNSUPPORTED = 1, 2, 3, 4, 5
# Value tags
UNSUPPORTED_VALUE, UNKNOWN, NO_VALUE = 0x10, 0x12, 0x13
INTEGER, BOOLEAN, ENUM = 0x21, 0x22, 0x23
OCTETS, DATETIME, RESOLUTION, RANGE = 0x30, 0x31, 0x32, 0x33
BEGIN_COLLECTION, TEXT_LANG, NAME_LANG, END_COLLECTION = 0x34, 0x35, 0x36, 0x37
TEXT, NAME, KEYWORD, URI, URI_SCHEME = 0x41, 0x42, 0x44, 0x45, 0x46
CHARSET, LANGUAGE, MIME = 0x47, 0x48, 0x49
_MEMBER_NAME = 0x4A

_OUT_OF_BAND = range(0x10, 0x20)
MAX_ATTRIBUTES = 256 * 1024  # bytes before the document starts
_MAX_DEPTH = 8


class ProtocolError(Exception):
    pass


class Attribute(NamedTuple):
    name: str
    tag: int
    values: list[Any]


def attr(name: str, tag: int, *values: Any) -> Attribute:
    """Collections are lists of Attributes, ranges and resolutions tuples."""
    return Attribute(name, tag, list(values))


Group = tuple[int, list[Attribute]]


@dataclass
class Message:
    code: int  # operation in a request, status in a response
    request_id: int
    groups: list[Group] = field(default_factory=list)
    version: tuple[int, int] = (2, 0)

    def group(self, tag: int) -> dict[str, Attribute]:
        """All attributes in groups of this kind, by name."""
        return {a.name: a for group, attributes in self.groups if group == tag
                for a in attributes}


# ----------------------------------------------------------------- writing


def _value(tag: int, value: Any) -> bytes:
    if tag in _OUT_OF_BAND:
        return b""
    if tag in (INTEGER, ENUM):
        return struct.pack(">i", value)
    if tag == BOOLEAN:
        return b"\x01" if value else b"\x00"
    if tag == RANGE:
        return struct.pack(">ii", *value)
    if tag == RESOLUTION:
        return struct.pack(">iib", *value, 3)  # 3: dots per inch
    if tag == DATETIME:
        utc = value.astimezone(timezone.utc)
        return struct.pack(">HBBBBBBcBB", utc.year, utc.month, utc.day, utc.hour, utc.minute,
                           utc.second, utc.microsecond // 100_000, b"+", 0, 0)
    return value if isinstance(value, bytes) else str(value).encode()


def _field(tag: int, name: bytes, value: bytes) -> bytes:
    return struct.pack(">BH", tag, len(name)) + name + struct.pack(">H", len(value)) + value


def _attribute(attribute: Attribute) -> bytes:
    out = bytearray()
    name = attribute.name.encode()
    for value in attribute.values or [None]:
        if attribute.tag == BEGIN_COLLECTION:
            out += _field(BEGIN_COLLECTION, name, b"") + _collection(value)
        else:
            out += _field(attribute.tag, name, _value(attribute.tag, value))
        name = b""  # more values of the same attribute have no name
    return bytes(out)


def _collection(members: list[Attribute]) -> bytes:
    out = bytearray()
    for member in members:
        out += _field(_MEMBER_NAME, b"", member.name.encode())
        out += _attribute(Attribute("", member.tag, member.values))
    return bytes(out) + _field(END_COLLECTION, b"", b"")


def encode(message: Message) -> bytes:
    out = bytearray(struct.pack(">BBHi", *message.version, message.code, message.request_id))
    for tag, attributes in message.groups:
        out.append(tag)
        for attribute in attributes:
            out += _attribute(attribute)
    out.append(END)
    return bytes(out)


# ----------------------------------------------------------------- reading


class _Reader:
    """Reads the attributes and leaves the stream at the document."""

    def __init__(self, stream: BinaryIO) -> None:
        self.stream = stream
        self.left = MAX_ATTRIBUTES

    def take(self, size: int) -> bytes:
        self.left -= size
        if self.left < 0:
            raise ProtocolError("The request has too many attributes.")
        data = bytearray()
        while len(data) < size:
            chunk = self.stream.read(size - len(data))
            if not chunk:
                raise ProtocolError("The request ended early.")
            data += chunk
        return bytes(data)

    def byte(self) -> int:
        return self.take(1)[0]

    def text(self) -> bytes:
        return self.take(struct.unpack(">H", self.take(2))[0])


def _parse(tag: int, data: bytes) -> Any:
    try:
        if tag in _OUT_OF_BAND:
            return None
        if tag in (INTEGER, ENUM):
            return struct.unpack(">i", data)[0]
        if tag == BOOLEAN:
            return struct.unpack(">?", data)[0]
        if tag == RANGE:
            return struct.unpack(">ii", data)
        if tag == RESOLUTION:
            return struct.unpack(">iib", data)[:2]
        if tag == DATETIME:
            year, month, day, hour, minute, second = struct.unpack(">HBBBBB", data[:7])
            return datetime(year, month, day, hour, minute, min(second, 59), tzinfo=timezone.utc)
        if tag in (TEXT_LANG, NAME_LANG):
            size = struct.unpack(">H", data[:2])[0]
            return data[4 + size:].decode()
        return data if tag == OCTETS or tag < 0x40 else data.decode()
    except (struct.error, ValueError) as exc:
        raise ProtocolError(f"An attribute has a bad value: {exc}") from None


def _read_collection(reader: _Reader, depth: int) -> list[Attribute]:
    if depth > _MAX_DEPTH:
        raise ProtocolError("Collections are nested too deeply.")
    members: list[Attribute] = []
    while True:
        tag = reader.byte()
        reader.text()  # members have no name here
        data = reader.text()
        if tag == END_COLLECTION:
            return members
        if tag == _MEMBER_NAME:
            members.append(Attribute(str(_parse(tag, data)), 0, []))
            continue
        if not members:
            raise ProtocolError("A collection is malformed.")
        value = _read_collection(reader, depth + 1) if tag == BEGIN_COLLECTION else _parse(tag, data)
        members[-1] = Attribute(members[-1].name, tag, [*members[-1].values, value])


def decode(stream: BinaryIO) -> Message:
    reader = _Reader(stream)
    major, minor, code, request_id = struct.unpack(">BBHi", reader.take(8))
    message = Message(code, request_id, version=(major, minor))
    attributes: list[Attribute] | None = None
    while True:
        tag = reader.byte()
        if tag == END:
            return message
        if tag < 0x10:
            attributes = []
            message.groups.append((tag, attributes))
            continue
        if attributes is None:
            raise ProtocolError("The request doesn't start with a group.")
        name = reader.text().decode(errors="replace")
        data = reader.text()
        value = _read_collection(reader, 0) if tag == BEGIN_COLLECTION else _parse(tag, data)
        if name:
            attributes.append(Attribute(name, tag, [value]))
        elif attributes:
            attributes[-1].values.append(value)
        else:
            raise ProtocolError("The request has a value without a name.")
