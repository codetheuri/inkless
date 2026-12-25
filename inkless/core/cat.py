"""The languages of "cat printers": small Bluetooth printers for notes and
photos, made for a phone app. They print 384 dots per line like any 58 mm
printer, but don't know ESC/POS.

The rest of Inkless doesn't notice: we take the ESC/POS it makes, get the
picture back out of it, and tell the cat to print that. There are two
languages, with the same kind of messages:

* Classic (GB01-GB03, GT01, MX05-MX10, X6 and many more): every line of dots
  is a command, and the printer says when it needs a pause.
* New (MXW01): one command announces the picture, which then goes to a
  channel of its own, and the printer says when it's done.

Makers don't document them. These are the parts that several independent
projects agree on; thanks to rbaron/catprinter, NaitLee/Cat-Printer,
jeremy46231/MXW01-catprinter, eigger/hass-catprinter and WerWolv.
"""

from __future__ import annotations

import itertools
import re
import threading
import time
from collections.abc import Iterable, Iterator
from typing import TYPE_CHECKING, NamedTuple

from .escpos import ESC, GS, INITIALIZE, PrinterStatus
from .transport import Cancelled, PrinterError, Progress
from .tuning import COMMANDS, DARKNESS, SPEED, Tuning

if TYPE_CHECKING:
    from .ble import BleTransport

ROW_BYTES = 384 // 8
BLANK = bytes(ROW_BYTES)
# ESC/POS has the leftmost dot in the highest bit, cats have it in the lowest.
_MIRROR = bytes(int(f"{i:08b}"[::-1], 2) for i in range(256))

# Names end in a part of the address, such as "GB02-1A2B", or not at all.
_NAME = re.compile(r"^((GB0\d|GT01|YT01|MX0\d|MX1\d|MXW01|MXTP|SC03H)([SP][HL])?(-[0-9A-F]{2,6})?"
                   r"|X[56]H?P?-[0-9A-F]{2,6})$", re.I)

ANSWER_SECONDS = 1.5
PAUSE_SECONDS = 60  # how long a printer may keep us waiting


def known_name(name: str) -> bool:
    return bool(_NAME.match(name))


# ------------------------------------------------------------ from ESC/POS


class Job(NamedTuple):
    rows: list[bytes]
    tuning: Tuning


_TUNINGS = {}
for _tuning in itertools.starmap(Tuning, itertools.product(DARKNESS, SPEED, COMMANDS)):
    if not _tuning.normal:
        _TUNINGS |= {_tuning.end(): Tuning(), _tuning.begin(): _tuning}


def read_job(data: bytes) -> Job:
    """The picture in ESC/POS made by Inkless, which uses few commands."""
    rows: list[bytes] = []
    tuning = Tuning()
    at = 0
    while at < len(data):
        head = data[at:at + 14]
        if head.startswith(INITIALIZE):
            at += len(INITIALIZE)
        elif head.startswith(GS + b"v0") and len(head) > 8:
            width, height = (int.from_bytes(head[i:i + 2], "little") for i in (4, 6))
            start, at = at + 8, at + 8 + width * height
            if width > ROW_BYTES:
                raise PrinterError("This printer only takes 58 mm paper. Choose that size, "
                                   "then print again.")
            if not width or at > len(data):
                raise PrinterError("The print data is damaged.")
            rows += [data[i:i + width].ljust(ROW_BYTES, b"\0") for i in range(start, at, width)]
        elif head.startswith(ESC + b"J") and len(head) > 2:
            rows += [BLANK] * head[2]
            at += 3
        elif head.startswith(GS + b"V"):
            at += 3  # cats have no cutter
        elif command := next((c for c in (head, head[:5]) if c in _TUNINGS), None):
            if not rows:  # later ones only put everything back to normal
                tuning = _TUNINGS[command]
            at += len(command)
        else:
            raise PrinterError("Cat printers can only print what Inkless has prepared, "
                               "not data made for another printer.")
    return Job(rows, tuning)


# ---------------------------------------------------------------- messages


def crc8(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc << 1 ^ (0x07 if crc & 0x80 else 0)) & 0xFF
    return crc


def message(preamble: bytes, command: int, payload: bytes) -> bytes:
    return (preamble + bytes((command, 0)) + len(payload).to_bytes(2, "little") + payload
            + bytes((crc8(payload), 0xFF)))


def read_messages(preamble: bytes, data: bytes) -> tuple[list[tuple[int, bytes]], bytes]:
    """The (command, payload) pairs in ``data``, and an unfinished one."""
    found = []
    while (start := data.find(preamble)) >= 0:
        data = data[start:]
        length = int.from_bytes(data[4:6], "little")
        if len(data) < 6 + length:
            return found, data
        found.append((data[2], data[6:6 + length]))
        data = data[8 + length:]  # some printers leave out the last two bytes
    return found, b""


class CatPrinter:
    """A cat we're connected to, whatever its language."""

    preamble: bytes
    status_command: int
    flow_command = 0xAE
    bytes_per_second: float

    def __init__(self, link: BleTransport) -> None:
        self._link = link
        self._heard: list[tuple[int, bytes]] = []
        self._unfinished = b""
        self._paused = False
        self._status: PrinterStatus | None = None
        self._moving = False  # printing or feeding, by its last status
        self._answers = False

    # What the languages differ in

    def _read_status(self, payload: bytes) -> tuple[PrinterStatus, bool]:
        raise NotImplementedError

    def _print(self, job: Job, progress: Progress, cancel: threading.Event) -> None:
        raise NotImplementedError

    def _stop(self) -> None:
        raise NotImplementedError

    # Talking

    def _message(self, command: int, payload: bytes = b"\0") -> bytes:
        return message(self.preamble, command, payload)

    def _say(self, command: int, payload: bytes = b"\0") -> None:
        self._link.send(self._message(command, payload))

    def _listen(self, seconds: float) -> None:
        """Take in what the printer says, waiting at most this long for it."""
        if not self._link.hears_answers:
            time.sleep(seconds)
            return
        while data := self._link.read(512, seconds):
            found, self._unfinished = read_messages(self.preamble, self._unfinished + data)
            for command, payload in found:
                if command == self.flow_command and payload:
                    self._paused = payload[0] != 0
                elif command == self.status_command and payload:
                    self._status, self._moving = self._read_status(payload)
                    self._answers = True
            self._heard += found
            seconds = 0

    def _wait_for(self, command: int, seconds: float,
                  cancel: threading.Event | None = None) -> bytes | None:
        """What the printer says about ``command``, or None if it's silent."""
        deadline = time.monotonic() + seconds
        while True:
            for i, (heard, payload) in enumerate(self._heard):
                if heard == command:
                    del self._heard[:i + 1]
                    return payload
            self._heard.clear()
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            if cancel is not None and cancel.is_set():
                raise Cancelled("Printing was cancelled.")
            self._listen(min(left, 0.2))

    def query_status(self, seconds: float | None = None,
                     cancel: threading.Event | None = None) -> PrinterStatus | None:
        self._listen(0)
        self._heard.clear()
        self._say(self.status_command)
        answer = self._wait_for(self.status_command, ANSWER_SECONDS if seconds is None else seconds,
                                cancel)
        return None if answer is None else self._status

    def _check(self) -> None:
        if self._status is not None and not self._status.ready:
            raise PrinterError(f"{self._link.info.name}: {self._status.summary}.")

    # Printing

    def write(self, data: bytes, progress: Progress | None = None,
              cancel: threading.Event | None = None) -> None:
        job = read_job(data)
        cancel = cancel or threading.Event()

        def report(sent: int, total: int) -> None:  # in bytes of ESC/POS, as others do
            if progress:
                progress(len(data) * sent // max(total, 1), len(data))

        if not job.rows:
            report(1, 1)
            return
        self._paused = False
        self._status = None
        try:
            self._print(job, report, cancel)
        except Cancelled:
            self._stop()
            raise

    def _batches(self, pieces: Iterable[bytes], limit: int) -> Iterator[bytes]:
        """As many whole pieces per write as fit."""
        batch = b""
        for piece in pieces:
            if batch and len(batch) + len(piece) > limit:
                yield batch
                batch = b""
            batch += piece
        if batch:
            yield batch

    def _stream(self, pieces: list[bytes], progress: Progress, cancel: threading.Event,
                *, picture: bool = False) -> None:
        """Send a lot, no faster than the paper comes out. Stops only between
        pieces: a printer that got half a message waits for the other half."""
        total, sent, next_time = sum(map(len, pieces)), 0, time.monotonic()
        progress(0, total)
        for batch in self._batches(pieces, self._link.write_limit):
            self._listen(0)
            self._wait_while_paused(cancel)
            self._check()
            if cancel.is_set():
                raise Cancelled("Printing was cancelled.")
            time.sleep(max(0.0, next_time - time.monotonic()))
            self._link.send(batch, picture=picture)
            next_time = max(next_time, time.monotonic()) + len(batch) / self.bytes_per_second
            sent += len(batch)
            progress(sent, total)

    def _wait_while_paused(self, cancel: threading.Event) -> None:
        deadline = time.monotonic() + PAUSE_SECONDS
        while self._paused:
            self._check()
            if cancel.is_set():
                raise Cancelled("Printing was cancelled.")
            if time.monotonic() > deadline:
                raise PrinterError(f"{self._link.info.name} stopped in the middle of the print. "
                                   "Check its paper and battery, then switch it off and on.")
            self._listen(0.2)


# ---------------------------------------------------------------- classic


class ClassicCat(CatPrinter):
    preamble = b"\x51\x78"
    status_command = 0xA3
    bytes_per_second = 5_000  # about 90 lines, or 11 mm of paper

    _ROW, _QUALITY, _LATTICE, _ENERGY, _SPEED, _MODE = 0xA2, 0xA4, 0xA6, 0xAF, 0xBD, 0xBE
    _BEGIN = bytes.fromhex("aa551738445f5f5f44382c")
    _END = bytes.fromhex("aa55170000000000000017")
    # Of 65535. Makers' own apps use 5000 to 17500, other projects up to
    # 24576. Some cats may not protect themselves from overheating, so no more.
    _ENERGIES = {"normal": 12_000, "light": 8_000, "dark": 16_000, "darker": 20_000,
                 "darkest": 24_000}
    _SPEEDS = {"normal": 32, "slow": 48}  # higher is slower

    def _read_status(self, payload: bytes) -> tuple[PrinterStatus, bool]:
        flags = payload[0]
        return PrinterStatus(paper_out=bool(flags & 0x01), cover_open=bool(flags & 0x02),
                             overheated=bool(flags & 0x04), battery_low=bool(flags & 0x08),
                             ), bool(flags & 0x80)

    def _print(self, job: Job, progress: Progress, cancel: threading.Event) -> None:
        energy = self._ENERGIES[job.tuning.darkness]
        self._stream([
            self._message(self._QUALITY, b"\x32"),
            self._message(self._SPEED, bytes((self._SPEEDS[job.tuning.speed],))),
            self._message(self._ENERGY, energy.to_bytes(2, "little")),
            self._message(self._MODE, b"\x01"),
            self._message(self._LATTICE, self._BEGIN),
            # Blank lines feed the paper too. There's a command for that, but
            # several models get it wrong.
            *(self._message(self._ROW, row.translate(_MIRROR)) for row in job.rows),
            self._message(self._LATTICE, self._END),
        ], progress, cancel)
        self._wait_until_printed(10 + len(job.rows) / 30, cancel)

    def _wait_until_printed(self, seconds: float, cancel: threading.Event) -> None:
        """Hanging up too early could lose the end of the print."""
        deadline = time.monotonic() + seconds
        while (left := deadline - time.monotonic()) > 0:
            # Some answer only once everything before the question is printed.
            if self.query_status(left if self._answers else min(left, 3), cancel) is None:
                return
            self._check()
            if not self._moving:
                return
            if cancel.wait(0.3):
                raise Cancelled("Printing was cancelled.")

    def _stop(self) -> None:
        self._say(self._LATTICE, self._END)


# -------------------------------------------------------------------- new


class NewCat(CatPrinter):
    preamble = b"\x22\x21"
    status_command = 0xA1
    bytes_per_second = 3_200  # about 67 lines, or 8 mm of paper

    _INTENSITY, _START, _DONE, _CANCEL, _FLUSH = 0xA2, 0xA9, 0xAA, 0xAC, 0xAD
    _INTENSITIES = {"normal": 0x5D, "light": 0x58, "dark": 0x5F, "darker": 0x60, "darkest": 0x62}
    _MIN_ROWS, _MAX_ROWS = 90, 0xFFFF
    _BUSY_SECONDS = 60

    def _read_status(self, payload: bytes) -> tuple[PrinterStatus, bool]:
        moving = payload[0] != 0
        if len(payload) < 8 or not payload[6]:
            return PrinterStatus(), moving
        code = payload[7]
        return PrinterStatus(paper_out=code in (1, 9), cover_open=code == 2, overheated=code == 4,
                             battery_low=code == 8, error=True), moving

    def _print(self, job: Job, progress: Progress, cancel: threading.Event) -> None:
        # It has no known command for its speed.
        self._say(self._INTENSITY, bytes((self._INTENSITIES[job.tuning.darkness],)))
        rows = [row.translate(_MIRROR) for row in job.rows]
        rows += [BLANK] * (self._MIN_ROWS - len(rows))  # shorter prints don't come out
        for start in range(0, len(rows), self._MAX_ROWS):
            part = rows[start:start + self._MAX_ROWS]
            self._start(len(part), cancel)
            self._stream(part, lambda sent, _total, start=start: progress(
                start * ROW_BYTES + sent, len(rows) * ROW_BYTES), cancel, picture=True)
            self._say(self._FLUSH)
            self._wait_for(self._DONE, 20 + len(part) / 15, cancel)
            self._check()

    def _start(self, rows: int, cancel: threading.Event) -> None:
        name = self._link.info.name
        deadline = time.monotonic() + self._BUSY_SECONDS
        while True:
            self._say(self._START, rows.to_bytes(2, "little") + b"\x30\x00")
            answer = self._wait_for(self._START, 5, cancel)
            if answer is None:
                raise PrinterError(f"{name} doesn't answer. Switch it off and on, then try again.")
            if answer[:1] in (b"", b"\x00"):
                return
            if answer[:1] != b"\x01" or time.monotonic() > deadline:  # 1 is busy
                self.query_status()
                self._check()
                raise PrinterError(f"{name} refused to print. Switch it off and on, then try again.")
            if cancel.wait(0.4):
                raise Cancelled("Printing was cancelled.")

    def _stop(self) -> None:
        self._say(self._CANCEL)


def meet(link: BleTransport, picture_channel: bool) -> CatPrinter | None:
    """Find out which language a printer speaks, by asking how it is in both.
    None if it's no cat at all: other gadgets use the same Bluetooth chip."""
    new = link.info.name.upper().startswith("MXW")
    languages = [NewCat, ClassicCat] if new else [ClassicCat, NewCat]
    if not picture_channel:
        languages = [ClassicCat]
    cats = [language(link) for language in languages]
    for cat in cats:
        if cat.query_status() is not None:
            return cat
    return cats[0] if known_name(link.info.name) else None
